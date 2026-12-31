"""Evidence integrity, chain of custody and audit trail.

<case>/evidence/
  hashes.csv        SHA-256 + size of every file in the acquired backup (sorted by path)
  evidence.json     summary: file count, bytes, digest of hashes.csv, when / by whom
  custody.jsonl     chain-of-custody entries (acquired, hashed, decrypted, analysed, exported, verified, deleted…)
  audit.jsonl       every action taken in the GUI for this case (pages, downloads, exports, deletions)

Entries are append-only JSON lines; each line carries the SHA-256 of the previous line, so editing or
removing an earlier line breaks the chain and is detected by verify_chain(). A sidecar "<log>.head" file stores
the entry count and the hash of the last line, so cutting entries off the end (or deleting the log) is detected
too. The hashes are not keyed: someone who can rewrite every file can rebuild a consistent chain, so export the
head hash (it is printed in the PDF report) to anchor it outside this computer.

DATA_DIR/_deletions.jsonl is a hash-chained log kept OUTSIDE the case folders: deleting a whole case records
who deleted what, when, and the final custody head hash there, because the case's own logs are deleted with it.
"""
import csv
import getpass
import hashlib
import io
import json
import os
import platform
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__

_lock = threading.Lock()
_summary_lock = threading.Lock()


def _dir(case) -> Path:
    if not (case.path / "case.json").exists():
        raise FileNotFoundError(f"case {case.id} no longer exists")   # never recreate a deleted case folder
    d = case.path / "evidence"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _append(path: Path, entry: dict):
    with _lock:
        prev = ""
        if path.exists():
            lines = [x for x in path.read_bytes().split(b"\n") if x]
            if lines:
                prev = hashlib.sha256(lines[-1]).hexdigest()
        entry = {"time": time.strftime("%Y-%m-%d %H:%M:%S%z"), **entry, "prev": prev}
        # ensure_ascii: no raw U+2028/U+0085 etc. in the file, so every reader splits lines identically
        line = json.dumps(entry, ensure_ascii=True, default=str)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
            f.flush()
            os.fsync(f.fileno())
        n = len(path.read_bytes().split(b"\n")) - 1
        hp = _head_path(path)
        tmp = hp.with_name(hp.name + ".tmp")
        tmp.write_text(json.dumps({"entries": n, "head": hashlib.sha256(line.encode()).hexdigest()}))
        os.replace(tmp, hp)                         # atomic: a crash leaves the old head, never a corrupt one


def _head_path(path: Path) -> Path:
    return path.with_name(path.name + ".head")


def head(path: Path) -> dict:
    """{'entries': n, 'head': sha256 of the last line} as recorded when the log was last written."""
    hp = _head_path(path)
    try:
        return json.loads(hp.read_text()) if hp.exists() else {}
    except ValueError:
        return {"entries": -1, "head": "corrupt"}


def _read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for raw in path.read_bytes().split(b"\n"):    # split exactly like verify_chain (bytes, \n only)
        if not raw:
            continue
        line = raw.decode("utf-8", errors="replace")
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({"time": "?", "action": "CORRUPT LINE", "detail": line[:200]})
    return out


def verify_chain(path: Path) -> tuple[bool, int]:
    """(chain intact, index of first broken line or -1). Also fails when entries were cut off the end or the
    log was deleted while its head record remains."""
    h = head(path)
    if not path.exists():
        return (False, 0) if h else (True, -1)
    lines = [x for x in path.read_bytes().split(b"\n") if x]
    prev = ""
    for i, line in enumerate(lines):
        try:
            if json.loads(line).get("prev", "") != prev:
                return False, i
        except ValueError:
            return False, i
        prev = hashlib.sha256(line).hexdigest()
    if h and (h.get("entries") != len(lines) or h.get("head") != prev):
        return False, min(len(lines), max(int(h.get("entries") or 0), 0))
    return True, -1


def custody(case, action: str, detail: str = "", **extra):
    examiner = case.meta.get("examiner") or getpass.getuser()
    _append(_dir(case) / "custody.jsonl", {"action": action, "detail": detail, "examiner": examiner,
                                           "host": platform.node(), "tool": f"iFLab {__version__}", **extra})


def audit(case, action: str, detail: str = "", **extra):
    _append(_dir(case) / "audit.jsonl", {"action": action, "detail": detail, **extra})


def custody_log(case) -> list[dict]:
    return _read(case.path / "evidence" / "custody.jsonl")


def audit_log(case, limit: int = 2000) -> list[dict]:
    return _read(case.path / "evidence" / "audit.jsonl")[-limit:]


# ------------------------------------------------------------------ hashing
def sha256_file(p: Path, buf: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(buf):
            h.update(chunk)
    return h.hexdigest()


def _parallel(fn, items, progress=None) -> list:
    """Hashing releases Python's lock, so a few threads read and hash side by side. Order is kept."""
    out, n = [], max(len(items), 1)
    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as pool:
        for i, r in enumerate(pool.map(fn, items)):
            out.append(r)
            if progress and i % 200 == 0:
                progress(i / n * 100)
    return out


def _hash_tree(root: Path, progress=None) -> list[tuple[str, int, str]]:
    if root.is_file():                                   # an archive: the evidence is that one file
        return [(root.name, root.stat().st_size, sha256_file(root))]
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink() and p.name != ".DS_Store")
    return _parallel(lambda p: (p.relative_to(root).as_posix(), p.stat().st_size, sha256_file(p)), files, progress)


# ------------------------------------------------------------------ working copy and results
WORK_CSV, RESULT_CSV = "working-copy.csv", "results.csv"
_AI_MARK = b"c2pa", b"igitalSourceType"


def _fingerprint(p: Path) -> tuple[int, str, str, str, str, bool]:
    """(size, SHA-256, MD5, SHA-1, type by content, carries content credentials) in one read."""
    from .artifacts.decode import magic_bytes
    sha, md, sh1, size, head, mark, tail = hashlib.sha256(), hashlib.md5(), hashlib.sha1(), 0, b"", False, b""
    with open(p, "rb") as f:
        while chunk := f.read(1 << 20):
            head = head or chunk[:512]
            size += len(chunk)
            for h in (sha, md, sh1):
                h.update(chunk)
            if not mark:
                window = tail + chunk
                mark = any(m in window for m in _AI_MARK)
                tail = chunk[-20:]
    return size, sha.hexdigest(), md.hexdigest(), sh1.hexdigest(), magic_bytes(head), mark


def hash_working_copy(case, log=print, progress=None) -> dict:
    """SHA-256 and MD5 of every file the analysis reads, plus a check against the checksums the phone itself
    stored in the backup's manifest (iOS records one for part of the files)."""
    import plistlib
    import sqlite3
    root = case.decrypted_dir
    if not root:
        raise RuntimeError("No decrypted working copy to hash.")
    t0, src = time.time(), case.backup_dir
    con = sqlite3.connect(f"file:{root / 'Manifest.db'}?mode=ro&immutable=1", uri=True)
    items = con.execute("select fileID, domain, relativePath, file from Files where flags = 1 order by domain, relativePath").fetchall()
    con.close()

    def one(it):
        fid, domain, rel, blob = it
        p = root / fid[:2] / fid
        if not p.is_file():
            return (f"{domain}/{rel}", fid, None, "", "", "missing", "", "")
        size, sha, md, sh1, kind, mark = _fingerprint(p)
        phone = ""
        try:
            objs = plistlib.loads(blob)["$objects"]
            ref = objs[1].get("Digest")
            want = ref if isinstance(ref, bytes) else objs[ref.data] if ref is not None else None
            want = want.get("NS.data") if isinstance(want, dict) else want
            if want and len(want) == 20:
                phone = "match" if want.hex() == sh1 else "differs"
                raw = next((x for x in (src / fid[:2] / fid, src / fid) if x.is_file()), None) if src and src != root and src.is_dir() else None
                if phone == "differs" and not raw:
                    phone = "not checked"                              # it covers the encrypted file, which is not at hand
                elif phone == "differs":       # some are of the file as stored, still encrypted
                    phone = "match" if hashlib.sha1(raw.read_bytes()).digest() == want else "differs"
        except Exception:
            pass
        return (f"{domain}/{rel}", fid, size, sha, md, kind, phone, "yes" if mark else "")
    rows = _parallel(one, items, progress)
    for p in sorted(root.iterdir()):                       # Manifest.db and the other lists of the backup itself
        if p.is_file() and p.name != ".DS_Store":
            size, sha, md, _, kind, _ = _fingerprint(p)
            rows.append((f"(backup index)/{p.name}", p.name, size, sha, md, kind, "", ""))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["path", "file_id", "bytes", "sha256", "md5", "type", "phone_checksum", "content_credentials"])
    w.writerows(rows)
    data = buf.getvalue().encode()
    (_dir(case) / WORK_CSV).write_bytes(data)
    ok, bad = (sum(r[6] == x for r in rows) for x in ("match", "differs"))
    s = {"files": sum(r[2] is not None and len(r[1]) == 40 for r in rows), "bytes": sum(r[2] or 0 for r in rows), "missing": sum(r[2] is None for r in rows),
         "csv_sha256": hashlib.sha256(data).hexdigest(), "phone_match": ok, "phone_differs": bad,
         "hashed_at": time.strftime("%Y-%m-%d %H:%M:%S%z"), "seconds": round(time.time() - t0, 1)}
    _update_summary(case, "working_copy", s)
    custody(case, "working copy hashed", f"{s['files']:,} files, SHA-256 and MD5 - list SHA-256 {s['csv_sha256']}; checksums stored by the "
                                         f"phone: {ok:,} match, {bad:,} differ")
    log(f"   {s['files']:,} working-copy files hashed in {s['seconds']}s; {ok:,} of {ok + bad:,} checksums stored by the phone match")
    return s


def digests(case) -> dict:
    """file_id -> (SHA-256, MD5, type, has content credentials) from the working-copy list."""
    p = case.path / "evidence" / WORK_CSV
    if not p.exists():
        return {}
    with open(p, newline="", encoding="utf-8") as f:
        return {r["file_id"]: (r["sha256"], r["md5"], r["type"], bool(r["content_credentials"])) for r in csv.DictReader(f)}


RESULTS = ["case.db", "artifacts.db", "keychain.db", "report.html", "report.pdf", "device_info.json"]


def _result_files(case) -> list[Path]:
    out = [case.path / n for n in RESULTS] + [case.path / "evidence" / n for n in ("hashes.csv", WORK_CSV)]
    for d in (case.mvt_dir, case.logs_dir, case.path / "sysdiagnose"):
        if d.exists():
            out += [p for p in d.rglob("*") if p.is_file() and not p.is_symlink() and p.name != ".DS_Store"]
    return sorted(p for p in out if p.is_file())


def hash_results(case, log=print, progress=None) -> dict:
    """SHA-256 of everything the tool produced or collected besides the backup: databases, reports, scan output, device logs."""
    rows = _parallel(lambda p: (p.relative_to(case.path).as_posix(), p.stat().st_size, sha256_file(p)), _result_files(case), progress)
    data = _csv(rows)
    (_dir(case) / RESULT_CSV).write_bytes(data)
    s = {"files": len(rows), "bytes": sum(r[1] for r in rows), "csv_sha256": hashlib.sha256(data).hexdigest(),
         "hashed_at": time.strftime("%Y-%m-%d %H:%M:%S%z")}
    _update_summary(case, "results", s)
    custody(case, "results hashed", f"{s['files']:,} files - list SHA-256 {s['csv_sha256']}")
    log(f"   {s['files']:,} result files hashed")
    return s


def _update_summary(case, key: str, value: dict):
    with _summary_lock:
        p = _dir(case) / "evidence.json"
        d = json.loads(p.read_text()) if p.exists() else {}
        if key:
            d[key] = value
        else:
            d.update(value)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, indent=2))
        os.replace(tmp, p)


def _check_list(case, name: str, digest: str | None, folder: Path | None, key: str, progress=None) -> dict:
    """Compare files on disk with one hash list."""
    p = case.path / "evidence" / name
    data = p.read_bytes()
    want = {r[key]: r["sha256"] for r in csv.DictReader(io.StringIO(data.decode())) if r["sha256"]}

    def one(k):
        f = folder / k[:2] / k if key == "file_id" and len(k) == 40 else folder / k
        return k, sha256_file(f) if f.is_file() else None
    got = dict(_parallel(one, sorted(want), progress))
    return {"files": len(want), "hash_list_intact": hashlib.sha256(data).hexdigest() == digest,
            "changed": sorted(k for k, h in got.items() if h and h != want[k])[:200], "missing": sorted(k for k, h in got.items() if not h)[:200]}


def _csv(rows) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["path", "bytes", "sha256"])
    w.writerows(rows)
    return buf.getvalue().encode()


def hash_evidence(case, log=print, progress=None) -> dict:
    root = case.backup_dir
    if not root or not root.exists():
        raise RuntimeError("No backup folder to hash.")
    t0 = time.time()
    rows = _hash_tree(root, progress)
    data = _csv(rows)
    d = _dir(case)
    (d / "hashes.csv").write_bytes(data)
    summary = {"source": str(root), "files": len(rows), "bytes": sum(r[1] for r in rows),
               "hashes_csv_sha256": hashlib.sha256(data).hexdigest(),
               "manifest_db_sha256": next((r[2] for r in rows if r[0] == "Manifest.db"), ""),
               "hashed_at": time.strftime("%Y-%m-%d %H:%M:%S%z"), "seconds": round(time.time() - t0, 1)}
    _update_summary(case, "", summary)
    custody(case, "hashed", f"{summary['files']:,} files, {summary['bytes'] / 1e9:.2f} GB - "
                            f"hash list SHA-256 {summary['hashes_csv_sha256']}", source=str(root))
    log(f"   {summary['files']:,} files hashed (SHA-256) in {summary['seconds']}s")
    return summary


def evidence_summary(case) -> dict:
    p = case.path / "evidence" / "evidence.json"
    return json.loads(p.read_text()) if p.exists() else {}


def verify_evidence(case, log=print, progress=None) -> dict:
    """Re-hash the backup and compare with hashes.csv."""
    p = case.path / "evidence" / "hashes.csv"
    if not p.exists():
        raise RuntimeError("This case has no hash list yet - hash the evidence first.")
    data = p.read_bytes()
    summ = evidence_summary(case)
    list_ok = hashlib.sha256(data).hexdigest() == summ.get("hashes_csv_sha256")
    old = {r["path"]: (int(r["bytes"]), r["sha256"]) for r in csv.DictReader(io.StringIO(data.decode()))}
    new = {path: (size, h) for path, size, h in _hash_tree(case.backup_dir, progress)}
    changed = sorted(k for k in old.keys() & new.keys() if old[k] != new[k])
    missing = sorted(old.keys() - new.keys())
    added = sorted(new.keys() - old.keys())
    more = {}
    for key, name, folder, col in (("working_copy", WORK_CSV, case.decrypted_dir, "file_id"), ("results", RESULT_CSV, case.path, "path")):
        if folder and (case.path / "evidence" / name).exists():
            more[key] = _check_list(case, name, (summ.get(key) or {}).get("csv_sha256"), folder, col)
    ok = list_ok and not (changed or missing or added) and all(
        x["hash_list_intact"] and not x["changed"] and not x["missing"] for x in more.values())
    res = {"ok": ok, "hash_list_intact": list_ok, "files": len(new), "changed": changed[:200],
           "missing": missing[:200], "added": added[:200], **more, "verified_at": time.strftime("%Y-%m-%d %H:%M:%S%z")}
    (case.path / "evidence" / "verify.json").write_text(json.dumps(res, indent=2))
    custody(case, "verified", "MATCH - evidence unchanged since hashing" if ok else
            f"MISMATCH - {len(changed)} changed, {len(missing)} missing, {len(added)} added, "
            f"hash list {'intact' if list_ok else 'MODIFIED'}; " + "; ".join(
                f"{k.replace('_', ' ')}: {len(x['changed'])} changed, {len(x['missing'])} missing" for k, x in more.items()))
    log(f"   verification: {'all files match' if ok else 'MISMATCH'}")
    return res


# ------------------------------------------------------------------ deletion log (outside case folders)
def deletions_path() -> Path:
    from . import config
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return config.DATA_DIR / "_deletions.jsonl"


def record_deletion(case, what: str, status: str, detail: str = "", **extra):
    """Append to the global, hash-chained deletion log. Used for whole-case deletion (whose own logs vanish)."""
    log = case.path / "evidence" / "custody.jsonl"
    try:
        ev = evidence_summary(case)
    except (ValueError, OSError):
        ev = {"hashes_csv_sha256": "unreadable evidence.json"}
    _append(deletions_path(), {
        "case_id": case.id, "case_name": case.meta.get("name", ""), "what": what, "status": status,
        "detail": detail, "examiner": case.meta.get("examiner") or getpass.getuser(), "host": platform.node(),
        "device": case.meta.get("device_name", ""), "created": case.meta.get("created", ""),
        "custody_entries": len(_read(log)), "custody_head": head(log).get("head", ""),
        "evidence_hash_list": ev.get("hashes_csv_sha256", ""), "tool": f"iFLab {__version__}", **extra})


def deletion_log() -> list[dict]:
    from . import config
    return _read(config.DATA_DIR / "_deletions.jsonl")
