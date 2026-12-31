"""The automated workflow: device -> backup -> decrypt -> spyware scan -> analysis -> report.

Every step is read-only towards the phone: nothing on the device is modified except
turning ON backup encryption (needed so iOS includes Health, Keychain, call history...).
Steps that don't depend on each other run side by side: the indicator download during the backup; hashing, the
crash-log copy, the sysdiagnose and decryption after it. The analysis reads only the hashed working copy.
Passwords are held in memory only, passed to child processes through environment
variables and masked in every log line.
"""
import json
import shutil
import sqlite3
import sys
from pathlib import Path

from . import custody, device, keychain, sources
from .analysis import run_analysis
from .cases import Case, list_cases
from .jobs import MANAGER, Job
from .report import build_pdf, build_report

SYSDIAG = "Sysdiagnose (press buttons on phone)"
HASH = "Hash evidence (SHA-256)"
WORK = "Hash working copy"
SEAL = "Hash results"
KEYCHAIN = "Decrypt keychain"
ACQUIRE_STEPS = ["Device snapshot", "Backup encryption", "Update spyware indicators", "Full backup", HASH,
                 "Crash & diagnostic logs", SYSDIAG, "Decrypt backup", WORK, KEYCHAIN, "Spyware scan (mvt)",
                 "Analyze artifacts", "Build report", SEAL]
IMPORT_STEPS = ["Check backup", "Update spyware indicators", HASH, "Decrypt backup", WORK, KEYCHAIN, "Spyware scan (mvt)",
                "Analyze artifacts", "Build report", SEAL]
HASH_STEPS = [HASH]
VERIFY_STEPS = ["Verify evidence"]
EXPORT = "Export all results"
EXPORT_STEPS = [EXPORT]
KEYCHAIN_STEPS = [KEYCHAIN, "Analyze artifacts", "Build report", SEAL]
ANALYZE_STEPS = [WORK, "Analyze artifacts", "Build report", SEAL]
SYSDIAG_STEPS = [SYSDIAG, "Analyze artifacts", "Build report", SEAL]
SYSDIAG_IMPORT_STEPS = ["Import sysdiagnose archive", "Analyze artifacts", "Build report", SEAL]

BACKUP_ERRORS = {
    "208": "The phone is locked or the passcode prompt was not answered. Unlock the phone, keep the "
           "screen on, and enter the passcode on the phone when it asks.",
    "-4": "The phone was disconnected or the connection dropped. Re-plug the cable and retry.",
    "105": "Not enough free space on this computer for the backup.",
}


def manifest_readable(folder: Path) -> bool:
    """True when Manifest.db is plain SQLite (unencrypted or already decrypted backup)."""
    p = folder / "Manifest.db"
    if not p.exists():
        return False
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        con.execute("select count(*) from Files").fetchone()
        con.close()
        return True
    except sqlite3.DatabaseError:
        return False


# ----------------------------------------------------------------- steps
def _snapshot(job: Job, case: Case, udid: str):
    job.begin("Device snapshot")
    info = device.info(udid)
    safe = {k: (v if isinstance(v, (str, int, float, bool)) else str(v)) for k, v in info.items()
            if not isinstance(v, bytes)}
    for dom in ("com.apple.mobile.battery", "com.apple.disk_usage", "com.apple.mobile.backup"):
        try:
            for k, v in device.info(udid, dom).items():
                if not isinstance(v, (bytes, dict, list)):
                    safe[f"{dom}:{k}"] = v
        except device.DeviceError:
            pass
    (case.path / "device_info.json").write_text(json.dumps(safe, indent=2, default=str))
    case.meta.update({"device_name": info.get("DeviceName"), "ios": info.get("ProductVersion"),
                      "product_type": info.get("ProductType"), "timezone": info.get("TimeZone")})
    case.save()
    job.finish("Device snapshot", f"{info.get('DeviceName')} - iOS {info.get('ProductVersion')}")


def _encryption(job: Job, udid: str, password: str):
    job.begin("Backup encryption")
    enc = device.backup_encrypted(udid)
    if enc:
        job.finish("Backup encryption", "already enabled - the password you entered will be used to decrypt")
        return
    job.log("Encryption is OFF. Turning it ON so the backup includes Health, call history, "
            "Wi-Fi, Keychain and other protected data.")
    job.log(">>> Look at the phone: enter the PASSCODE when iOS asks. <<<")
    rc, out = job.run(["idevicebackup2", "-u", udid, "encryption", "on"],
                      env={"BACKUP_PASSWORD_NEW": password})
    if rc != 0 or not device.backup_encrypted(udid):
        raise RuntimeError("Could not enable backup encryption. Unlock the phone and retry, or enable "
                           "'Encrypt local backup' once in Finder/iTunes and enter the same password here.")
    job.finish("Backup encryption", "enabled")


def previous_backup(udid: str, exclude: str = "") -> tuple[Case, Path] | None:
    """The newest complete backup of this phone in another case, usable as the base of a fast re-acquisition."""
    for c in list_cases():                                   # newest first
        p = c.backup_root / udid
        if c.id != exclude and c.meta.get("udid") == udid and sources.detect(p) and \
                (p / "Status.plist").exists() and custody.evidence_summary(c) and not MANAGER.busy(c.id):
            return c, p
    return None


def _clone_previous(job: Job, case: Case, udid: str) -> bool:
    """Start from a copy-on-write clone of the last backup, so the phone only sends what changed since.
    The earlier case's evidence is never written to."""
    found = previous_backup(udid, case.id)
    if not found or sys.platform != "darwin":
        job.log("No earlier backup of this phone to build on - making a full backup.")
        return False
    old, src = found
    rc, _ = job.run(["cp", "-cR", str(src), str(case.backup_root / udid)])
    if rc != 0:
        shutil.rmtree(case.backup_root / udid, ignore_errors=True)
        job.log("The earlier backup could not be cloned (different disk?) - making a full backup.")
        return False
    custody.custody(case, "incremental base", f"cloned from case {old.id}, hash list SHA-256 "
                                              f"{custody.evidence_summary(old).get('hashes_csv_sha256', '')}")
    return True


def _backup(job: Job, case: Case, udid: str, incremental: bool = False):
    job.begin("Full backup")
    case.backup_root.mkdir(parents=True, exist_ok=True)
    based = incremental and _clone_previous(job, case, udid)
    job.log(">>> Keep the phone unlocked and connected. If it asks, enter the passcode on the phone. <<<")
    rc, tail = job.run(["idevicebackup2", "-u", udid, "backup"] + ([] if based else ["--full"]) + [str(case.backup_root)],
                       progress_re=r"(\d+(?:\.\d+)?)%\s+Finished")
    if rc != 0 or "Backup Successful" not in tail:
        hint = next((v for k, v in BACKUP_ERRORS.items() if f"ErrorCode {k}" in tail or f"error {k}" in tail),
                    "See the log above.")
        raise RuntimeError(f"Backup failed (exit {rc}). {hint}")
    n = sum(1 for _ in (case.backup_root / udid).rglob("*") if _.is_file())
    custody.custody(case, "acquired", f"{'incremental' if based else 'full'} logical backup over USB with "
                                      f"idevicebackup2: {n:,} files", udid=udid)
    job.finish("Full backup", f"{n:,} files saved" + (" (only changes were copied)" if based else ""))


def _crashlogs(job: Job, case: Case, udid: str):
    job.begin("Crash & diagnostic logs")
    case.logs_dir.mkdir(parents=True, exist_ok=True)
    # -k keeps the reports on the phone, -e extracts raw .ips files
    rc, _ = job.run(["idevicecrashreport", "-u", udid, "-k", "-e", str(case.logs_dir)])
    n = sum(1 for p in case.logs_dir.rglob("*") if p.is_file())
    job.finish("Crash & diagnostic logs", f"{n} reports copied (left on the phone)")


def _sysdiagnose(job: Job, case: Case, udid: str, required: bool = False):
    """Waits for a sysdiagnose the user triggers with the hardware buttons, then downloads it.
    iOS does not allow starting a sysdiagnose remotely."""
    job.begin(SYSDIAG)
    out = case.path / "sysdiagnose"
    out.mkdir(parents=True, exist_ok=True)
    job.log(">>> NOW: press Volume Up + Volume Down + Side button together for about 1 second, then let go. <<<")
    job.log(">>> The phone vibrates briefly. Keep it connected; building the archive takes 5-10 minutes. <<<")
    job.log("(Do not hold the buttons longer - that opens the power-off / Emergency SOS screen.)")
    try:
        rc, tail = job.run(["pymobiledevice3", "crash", "sysdiagnose", str(out), "-t", "1500", "--udid", udid])
    except RuntimeError as e:  # pymobiledevice3 missing
        rc, tail = 1, str(e)
    archives = sorted(out.glob("*.tar.gz"), key=lambda p: p.stat().st_mtime)
    if rc != 0 or not archives:
        msg = "not collected (timed out or pymobiledevice3 missing) - you can add one later from Manage case"
        if required:
            last = tail.strip().splitlines()[-1] if tail.strip() else ""
            raise RuntimeError(f"Sysdiagnose was not collected. {last}")
        job.finish(SYSDIAG, msg, "skipped")
        return
    a = archives[-1]
    custody.custody(case, "sysdiagnose collected", f"{a.name} SHA-256 {custody.sha256_file(a)}")
    job.finish(SYSDIAG, f"{a.name} ({a.stat().st_size / 1e6:,.0f} MB)")


def _decrypt(job: Job, case: Case, password: str):
    job.begin("Decrypt backup")
    src = case.backup_dir
    kind = sources.detect(src) if src else ""
    if not kind:
        raise RuntimeError("No backup or file system image found.")
    old_keys = kind == "backup" and sources.needs_old_keys(src)
    if kind != "backup" or old_keys:
        def progress(p):
            job.check_cancel()
            job.progress = p
        dest = case.path / "decrypted"
        if kind == "old-backup":
            r = sources.convert_old_backup(src, dest, password, job.log, progress)
        elif old_keys:
            if not password:
                raise RuntimeError("This backup is encrypted - enter its backup password.")
            r = sources.convert_ios10_backup(src, dest, password, job.log, progress)
        else:
            r = sources.convert_filesystem(src, dest, job.log, progress)
        case.meta.pop("decrypted_path", None)
        for k, v in sources.facts(dest).items():
            case.meta[k] = case.meta.get(k) or v
        case.save()
        custody.custody(case, "working copy made", f"{r['files']:,} files read from {src.name} (source left untouched)")
        job.finish("Decrypt backup", f"{r['files']:,} files ready")
        return
    if manifest_readable(src):
        case.meta["decrypted_path"] = str(src)
        case.save()
        job.finish("Decrypt backup", "backup is not encrypted - using it directly")
        return
    if not password:
        raise RuntimeError("This backup is encrypted - enter its backup password.")
    dest = case.path / "decrypted"
    rc, tail = job.run(["mvt-ios", "decrypt-backup", "-d", str(dest), str(src)],
                       env={"MVT_IOS_BACKUP_PASSWORD": password})
    if rc != 0 or not manifest_readable(dest):
        raise RuntimeError("Decryption failed - most likely a wrong backup password.")
    case.meta.pop("decrypted_path", None)
    case.save()
    custody.custody(case, "decrypted", "working copy created with mvt-ios decrypt-backup (original left untouched)")
    job.finish("Decrypt backup", "decrypted copy created")


def _iocs(job: Job):
    job.begin("Update spyware indicators")
    rc, _ = job.run(["mvt-ios", "download-iocs"])
    job.finish("Update spyware indicators", "updated" if rc == 0 else "offline - using cached indicators")


def _scan(job: Job, case: Case):
    job.begin("Spyware scan (mvt)")
    case.mvt_dir.mkdir(parents=True, exist_ok=True)
    rc, tail = job.run(["mvt-ios", "check-backup", "-o", str(case.mvt_dir), str(case.decrypted_dir)])
    if rc != 0:
        job.log("mvt reported a non-zero exit; continuing with the results it produced.")
    det = list(case.mvt_dir.glob("*_detected.json"))
    job.finish("Spyware scan (mvt)", f"{len(det)} module(s) with detections" if det else "no indicator matches")


def _analyze(job: Job, case: Case):
    job.begin("Analyze artifacts")
    stats = run_analysis(case, log=job.log, progress=lambda p: setattr(job, "progress", p), note=job.note)
    case.meta["analyzed"] = True
    case.meta["stats"] = stats
    case.save()
    custody.custody(case, "analyzed", f"{stats.get('events', 0):,} timeline events")
    job.finish("Analyze artifacts", f"{stats.get('events', 0):,} timeline events")


def _report(job: Job, case: Case):
    job.begin("Build report")
    path = build_report(case)
    pdf = build_pdf(case)
    custody.custody(case, "report built", f"{path.name} SHA-256 {custody.sha256_file(path)}; "
                                          f"{pdf.name} SHA-256 {custody.sha256_file(pdf)}")
    job.finish("Build report", f"{path.name} + {pdf.name}")
    _seal(job, case)


def _hash(job: Job, case: Case):
    job.begin(HASH)
    s = custody.hash_evidence(case, log=job.log, progress=lambda p: setattr(job, "progress", p))
    job.finish(HASH, f"{s['files']:,} files · list {s['hashes_csv_sha256'][:16]}…")


def _keychain(job: Job, case: Case, password: str, store_secrets: bool, required: bool = False):
    job.begin(KEYCHAIN)
    try:
        st = keychain.run(case, password, store_secrets, log=job.log)
    except Exception as e:
        if required:
            raise
        job.finish(KEYCHAIN, f"skipped: {e}", "skipped")
        return
    custody.custody(case, "keychain decrypted", f"{st['decrypted']} of {st['total']} items; "
                                                f"secret values {'stored' if store_secrets else 'NOT stored'}")
    job.finish(KEYCHAIN, f"{st['decrypted']:,} of {st['total']:,} items decrypted")


def _hash_work(job: Job, case: Case):
    job.begin(WORK)
    s = custody.hash_working_copy(case, log=job.log, progress=lambda p: setattr(job, "progress", p))
    job.finish(WORK, f"{s['files']:,} files" + (f"; {s['phone_match']:,} of {s['phone_match'] + s['phone_differs']:,} checksums made by the phone match"
                                                if s["phone_match"] + s["phone_differs"] else ""))


def _seal(job: Job, case: Case):
    job.begin(SEAL)
    s = custody.hash_results(case, log=job.log, progress=lambda p: setattr(job, "progress", p))
    job.finish(SEAL, f"{s['files']:,} files · list {s['csv_sha256'][:16]}…")
    job.result_ready = True


# ----------------------------------------------------------------- workflows
def acquire(job: Job, case: Case, udid: str, password: str, options: dict):
    job.add_secret(password)
    _snapshot(job, case, udid)
    _encryption(job, udid, password)

    def crashlogs():
        if options.get("crashlogs", True):
            _crashlogs(job, case, udid)
        else:
            job.skip("Crash & diagnostic logs", "disabled")

    def sysdiag():
        if options.get("sysdiagnose"):
            _sysdiagnose(job, case, udid)
        else:
            job.skip(SYSDIAG, "disabled")
    job.together(lambda: _indicators(job, options),
                 lambda: _backup(job, case, udid, bool(options.get("incremental"))))
    job.together(lambda: _hash(job, case), crashlogs, sysdiag, lambda: _unlock(job, case, password, options))
    _process(job, case, options)


def import_backup(job: Job, case: Case, password: str, options: dict):
    job.add_secret(password)
    job.begin("Check backup")
    src = case.backup_dir
    kind = sources.detect(src) if src else ""
    if not kind:
        raise RuntimeError(f"{src} is not an iPhone backup or file system image this app can read.")
    info = src / "Info.plist"
    if info.exists():
        import plistlib
        i = plistlib.loads(info.read_bytes())
        case.meta.update({"device_name": i.get("Device Name"), "ios": i.get("Product Version"),
                          "product_type": i.get("Product Type"), "udid": i.get("Target Identifier"),
                          "backup_date": str(i.get("Last Backup Date"))})
        case.save()
    job.finish("Check backup", {"archive": "full file system image", "filesystem": "full file system folder"}.get(kind) or
               ("iOS 4-9 backup, " if kind == "old-backup" else "") +
               ("encrypted" if sources.is_encrypted(src) and (kind == "old-backup" or not manifest_readable(src) or sources.needs_old_keys(src))
                else "not encrypted / already decrypted"))
    custody.custody(case, "imported", f"{kind} imported from {src}")
    job.together(lambda: _indicators(job, options), lambda: _hash(job, case),
                 lambda: _unlock(job, case, password, options))
    _process(job, case, options)


def _unlock(job: Job, case: Case, password: str, options: dict):
    _decrypt(job, case, password)
    _hash_work(job, case)
    if options.get("keychain") and password:
        _keychain(job, case, password, bool(options.get("store_secrets")))
    else:
        job.skip(KEYCHAIN, "not selected" if password else
                 "no backup password entered - decrypt it later on the Keychain page")


def _indicators(job: Job, options: dict):
    if options.get("update_iocs", True):
        _iocs(job)
    else:
        job.skip("Update spyware indicators", "disabled - using cached indicators")


def _process(job: Job, case: Case, options: dict):
    # mvt is both the spyware scanner AND the parser for calls, SMS, permissions,
    # data usage... so the scan always runs; only the indicator download is optional.
    _scan(job, case)
    _analyze(job, case)
    _report(job, case)


def hash_job(job: Job, case: Case):
    _hash(job, case)


def verify_job(job: Job, case: Case):
    job.begin("Verify evidence")
    r = custody.verify_evidence(case, log=job.log, progress=lambda p: setattr(job, "progress", p))
    if not r["ok"]:
        raise RuntimeError(f"Evidence does NOT match: {len(r['changed'])} changed, {len(r['missing'])} missing, "
                           f"{len(r['added'])} added, hash list {'intact' if r['hash_list_intact'] else 'modified'}")
    job.finish("Verify evidence", f"all {r['files']:,} files match")


def keychain_job(job: Job, case: Case, password: str, store_secrets: bool):
    job.add_secret(password)
    _keychain(job, case, password, store_secrets, required=True)
    _analyze(job, case)
    _report(job, case)


def collect_sysdiagnose(job: Job, case: Case, udid: str):
    _sysdiagnose(job, case, udid, required=True)
    _analyze(job, case)
    _report(job, case)


def import_sysdiagnose(job: Job, case: Case, src: Path):
    import shutil
    job.begin("Import sysdiagnose archive")
    if not src.is_file() or not src.name.endswith((".tar.gz", ".tgz", ".tar")):
        raise RuntimeError(f"{src} is not a sysdiagnose .tar.gz archive")
    out = case.path / "sysdiagnose"
    out.mkdir(parents=True, exist_ok=True)
    dest = out / src.name
    # copy() (not copy2): the import time becomes the mtime, so this archive is the one analysed next
    shutil.copy(src, dest)
    digest = custody.sha256_file(dest)
    custody.custody(case, "sysdiagnose imported", f"{src.name} from {src.parent} SHA-256 {digest}")
    job.finish("Import sysdiagnose archive", f"{src.name} copied into the case (SHA-256 {digest[:16]}…)")
    _analyze(job, case)
    _report(job, case)


def export_all(job: Job, case: Case):
    job.begin(EXPORT)
    from . import export
    r = export.build(case, log=job.log, progress=lambda p: (job.check_cancel(), setattr(job, "progress", p)))
    custody.custody(case, "exported", f"{r['name']}: {r['tables']} tables, {r['files']} files, SHA-256 {r['sha256']}")
    job.finish(EXPORT, f"{r['name']} ({r['bytes'] / 1e6:,.0f} MB)")
    job.result_ready = True


def reanalyze(job: Job, case: Case):
    _hash_work(job, case)
    _analyze(job, case)
    _report(job, case)
