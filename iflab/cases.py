"""Case folders: every acquisition/import lives in DATA_DIR/<case_id>/.

<case_id>/
  case.json        metadata (no passwords are ever stored)
  backup/          encrypted backup from the device (idevicebackup2)
  decrypted/       decrypted copy (mvt-ios decrypt-backup)
  mvt/             spyware scan results (mvt-ios check-backup)
  device-logs/     crash & diagnostic reports (idevicecrashreport)
  case.db          all parsed artifacts (SQLite) - what the GUI reads
  report.html      standalone report
"""
import json
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from . import config

ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")   # always used with fullmatch()
_deleting: set[str] = set()      # case ids being deleted: jobs must not start for them
_deleting_lock = threading.Lock()
_save_lock = threading.Lock()
_MISSING = object()


class Case:
    def __init__(self, case_id: str):
        if not isinstance(case_id, str) or not ID_RE.fullmatch(case_id):
            raise ValueError("bad case id")
        self.id = case_id
        self.path = config.DATA_DIR / case_id
        self.meta = {}
        p = self.path / "case.json"
        if p.exists():
            self.meta = json.loads(p.read_text())
        self._orig = json.loads(json.dumps(self.meta, default=str))   # snapshot for merge-on-save

    # ---- folders ----
    @property
    def backup_root(self) -> Path:
        return self.path / "backup"

    @property
    def backup_dir(self) -> Path | None:
        """Folder that contains Manifest.db (device backup or imported path)."""
        if self.meta.get("backup_path"):
            return Path(self.meta["backup_path"])
        udid = self.meta.get("udid")
        if udid and (self.backup_root / udid).exists():
            return self.backup_root / udid
        return None

    @property
    def decrypted_dir(self) -> Path | None:
        if self.meta.get("decrypted_path"):
            return Path(self.meta["decrypted_path"])
        d = self.path / "decrypted"
        return d if (d / "Manifest.db").exists() else None

    @property
    def mvt_dir(self) -> Path:
        return self.path / "mvt"

    @property
    def logs_dir(self) -> Path:
        return self.path / "device-logs"

    @property
    def db_path(self) -> Path:
        return self.path / "case.db"

    @property
    def analyzed(self) -> bool:
        return self.db_path.exists() and self.meta.get("analyzed")

    def save(self):
        """Write only the keys this object changed on top of what is on disk now, so a long-running job
        doesn't revert edits (name, examiner, notes) made in the GUI while it was running."""
        p = self.path / "case.json"
        if self._orig and not p.exists():
            return                                 # the case was deleted meanwhile: don't resurrect it
        self.path.mkdir(parents=True, exist_ok=True)
        with _save_lock:
            disk = json.loads(p.read_text()) if p.exists() else {}
            cur = json.loads(json.dumps(self.meta, default=str))
            for k, v in cur.items():
                if self._orig.get(k, _MISSING) != v:
                    disk[k] = v
            for k in self._orig.keys() - cur.keys():
                disk.pop(k, None)
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(disk, indent=2, default=str))
            tmp.replace(p)
            self.meta = disk
            self._orig = json.loads(json.dumps(disk))

    def db(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, check_same_thread=False)
        con.row_factory = sqlite3.Row
        return con

    def size_gb(self) -> float:
        total = 0
        for p in self.path.rglob("*"):
            try:
                if p.is_file() and not p.is_symlink():
                    total += p.stat().st_size
            except OSError:
                pass
        return round(total / 1e9, 2)


def create(name: str, examiner: str, notes: str, source: str, **extra) -> Case:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-")[:40] or "case"
    cid = time.strftime("%Y%m%d-%H%M%S-") + slug
    c = Case(cid)
    c.meta = {"name": name, "examiner": examiner, "notes": notes, "source": source,
              "created": time.strftime("%Y-%m-%d %H:%M:%S"), "analyzed": False, **extra}
    c.save()
    from . import custody
    custody.custody(c, "case opened", f"source: {source}", udid=extra.get("udid", ""),
                    backup_path=extra.get("backup_path", ""))
    return c


def list_cases() -> list[Case]:
    if not config.DATA_DIR.exists():
        return []
    out = []
    for p in sorted(config.DATA_DIR.iterdir(), reverse=True):
        if p.is_dir() and (p / "case.json").exists() and ID_RE.fullmatch(p.name):
            out.append(Case(p.name))
    return out


def is_deleting(case_id: str) -> bool:
    with _deleting_lock:
        return case_id in _deleting


class _Deleting:
    """Marks a case as being deleted for the duration of the block (jobs refuse to start meanwhile)."""

    def __init__(self, case_id: str):
        self.case_id = case_id

    def __enter__(self):
        from .jobs import MANAGER
        with MANAGER._lock:                       # lock order: MANAGER -> _deleting (same as JobManager.start)
            if any(j.case_id == self.case_id and j.state in ("queued", "running") for j in MANAGER.jobs.values()):
                raise ValueError("A job is running for this case - wait for it to finish or cancel it first.")
            with _deleting_lock:
                if self.case_id in _deleting:
                    raise ValueError("A deletion is already running for this case.")
                _deleting.add(self.case_id)

    def __exit__(self, *exc):
        with _deleting_lock:
            _deleting.discard(self.case_id)


def _check_root(c: Case) -> Path:
    """The case folder must be a real directory directly inside the data folder (not a symlink)."""
    if c.path.is_symlink() or c.path.resolve().parent != config.DATA_DIR.resolve():
        raise ValueError("refusing to delete outside the data folder")
    return c.path.resolve()


def delete_case(c: Case) -> int:
    """Removes only the case folder (never an imported backup that lives elsewhere). The case's own custody log
    is deleted with it, so the deletion is recorded in the data folder's deletion log first."""
    from . import custody
    _check_root(c)
    with _Deleting(c.id):
        size = _size(c.path)
        custody.record_deletion(c, "whole case", "started", f"{size / 1e9:.2f} GB")
        try:
            shutil.rmtree(c.path)
        except Exception as e:
            custody.record_deletion(c, "whole case", "FAILED", f"{type(e).__name__}: {e}")
            raise
        custody.record_deletion(c, "whole case", "deleted", f"{size / 1e9:.2f} GB freed")
        return size


def delete_decrypted(c: Case) -> bool:
    """Delete the decrypted working copy inside the case folder (see delete_component)."""
    return delete_component(c, "decrypted") > 0 if (c.path / "decrypted").exists() else False


# ------------------------------------------------------------------ storage & cleanup
# Parts of a case that can be deleted on their own. Paths are fixed and always inside the case folder;
# case.json and evidence/ (hashes, custody and audit logs) are never deletable individually.
COMPONENTS = [
    # key, label, relative paths, what deleting it means
    ("decrypted", "Decrypted backup copy", ["decrypted"],
     "Unencrypted copy of everything on the phone. Analysis results stay; file downloads, photo previews and "
     "re-analysis stop working until you import again."),
    ("backup", "Encrypted backup (acquired)", ["backup"],
     "The ORIGINAL EVIDENCE acquired from the phone. Hash verification will fail afterwards and the case "
     "can't be re-decrypted or re-analyzed."),
    # everything below can be regenerated from the backup
    ("ileapp", "Old iLEAPP output", ["ileapp"], "Left over from earlier versions of this app, which no longer uses iLEAPP. Safe to delete."),
    ("sysdiagnose", "Sysdiagnose", ["sysdiagnose"], "The sysdiagnose archive and the files extracted from it."),
    ("keychain", "Decrypted keychain", ["keychain.db"], "Keychain results (accounts, and secrets if stored)."),
    ("device_logs", "Crash & diagnostic logs", ["device-logs"], "Crash reports copied from the phone."),
    ("mvt", "Spyware scan results", ["mvt"], "mvt's JSON output and scan log."),
    ("reports", "Reports", ["report.html", "report.pdf"], "Generated HTML and PDF reports (rebuilt on re-analysis)."),
    ("exports", "Exports", ["exports"], "ZIP files made with Export everything."),
    ("analysis", "Analysis database", ["case.db", "artifacts.db"], "Parsed artifacts. The case shows as 'not analyzed' until re-analyzed."),
]


def _size(p: Path) -> int:
    if p.is_symlink():
        return 0
    if p.is_file():
        return p.stat().st_size
    total = 0
    for f in p.rglob("*"):
        try:
            if f.is_file() and not f.is_symlink():
                total += f.stat().st_size
        except OSError:
            pass
    return total


def storage(c: Case) -> list[dict]:
    out = []
    for key, label, rels, note in COMPONENTS:
        paths = [c.path / r for r in rels if (c.path / r).exists()]
        out.append({"key": key, "label": label, "note": note, "exists": bool(paths),
                    "bytes": sum(_size(p) for p in paths)})
    return out


def delete_component(c: Case, key: str) -> int:
    """Delete one part of a case; returns bytes freed. Never follows paths outside the case folder."""
    from . import custody
    comp = next((x for x in COMPONENTS if x[0] == key), None)
    if not comp:
        raise ValueError("unknown component")
    root = _check_root(c)
    with _Deleting(c.id):
        custody.custody(c, "deletion started", comp[1])
        freed, notes = 0, []
        try:
            for rel in comp[2]:
                p = c.path / rel
                if not p.exists() and not p.is_symlink():
                    continue
                if p.is_symlink() or root not in p.resolve().parents:
                    p.unlink()                       # remove the link only, never its target
                    notes.append(f"{rel} was a link pointing elsewhere: link removed, target untouched")
                    continue
                size = _size(p)
                shutil.rmtree(p) if p.is_dir() else p.unlink()
                freed += size
        except Exception as e:
            custody.custody(c, "deletion FAILED", f"{comp[1]}: {type(e).__name__}: {e} "
                                                  f"({freed / 1e6:,.1f} MB removed before the error)")
            raise
        if key == "analysis":
            c.meta["analyzed"] = False
            c.save()
        custody.custody(c, "deleted", f"{comp[1]} deleted ({freed / 1e6:,.1f} MB freed)"
                                      + ("; " + "; ".join(notes) if notes else ""))
        return freed


ORIGINAL = {"backup"}      # parts that are original evidence and cannot be regenerated
