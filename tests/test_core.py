"""Tests that run without a device: a tiny synthetic backup is analysed end to end,
and the web layer's security checks are exercised."""
import hashlib
import json
import plistlib
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _blob(size, mtime):
    """Minimal NSKeyedArchiver-like structure that Manifest.db stores per file."""
    return plistlib.dumps({"$objects": ["$null", {"Size": size, "LastModified": mtime}]}, fmt=plistlib.FMT_BINARY)


def _add(root: Path, con, domain, rel, data: bytes, mtime=1765000000):
    fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
    (root / fid[:2]).mkdir(exist_ok=True)
    (root / fid[:2] / fid).write_bytes(data)
    con.execute("insert into Files values (?,?,?,?,?)", (fid, domain, rel, 1, _blob(len(data), mtime)))


@pytest.fixture()
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("IFLAB_DATA", str(tmp_path / "cases"))
    from iflab import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "cases")
    backup = tmp_path / "backup"
    backup.mkdir()
    con = sqlite3.connect(backup / "Manifest.db")
    con.execute("create table Files (fileID text, domain text, relativePath text, flags int, file blob)")
    # an app with a time-in-app database
    tia = tmp_path / "tia.db"
    t = sqlite3.connect(tia)
    t.execute("create table intervals (start_walltime real, end_walltime real)")
    t.executemany("insert into intervals values (?,?)", [(1765000000, 1765000600), (1765090000, 1765090300)])
    t.commit()
    t.close()
    _add(backup, con, "AppDomain-com.example.app", "Documents/time_in_app_1.db", tia.read_bytes())
    _add(backup, con, "AppDomain-com.example.app", "Library/Caches/thumb.jpg", b"x" * 10)
    _add(backup, con, "AppDomain-com.other.app", "Documents/data.sqlite", b"y" * 20, mtime=1765100000)
    # Health database with one walking workout and its GPS route
    h = tmp_path / "health.sqlite"
    hc = sqlite3.connect(h)
    hc.executescript("""
      create table samples (data_id integer primary key, start_date real, end_date real, data_type int);
      create table quantity_samples (data_id int, quantity real);
      create table workouts (data_id integer primary key, total_distance real);
      create table workout_activities (ROWID integer primary key, owner_id int, is_primary_activity int,
             activity_type int, start_date real, end_date real, duration real, parent_activity_id int);
      create table workout_statistics (workout_activity_id int, data_type int, quantity real);
      create table data_series (data_id int, hfd_key int);
      create table location_series_data (series_identifier int, timestamp real, latitude real, longitude real,
             altitude real, speed real, horizontal_accuracy real);
      insert into samples values (10, 786000000, 786000600, 79), (11, 786000000, 786000600, 102);
      insert into workouts values (10, null);
      insert into workout_activities values (1, 10, 1, 52, 786000000, 786000600, 600, null);
      insert into workout_statistics values (1, 8, 1000);
      insert into data_series values (11, 7);
      insert into location_series_data values (7, 786000000, 27.70, 85.30, 1300, 1.4, 5),
             (7, 786000300, 27.705, 85.30, 1301, 1.4, 5), (7, 786000600, 27.71, 85.30, 1302, 1.4, 5);
    """)
    hc.commit()
    hc.close()
    _add(backup, con, "HealthDomain", "Health/healthdb_secure.sqlite", h.read_bytes())
    con.commit()
    con.close()
    # fake mvt results
    from iflab import cases
    c = cases.create("Test", "", "", "import", backup_path=str(backup), timezone="UTC")
    mvt = c.mvt_dir
    mvt.mkdir()
    (mvt / "applications.json").write_text(json.dumps([
        {"softwareVersionBundleId": "com.example.app", "itemName": "Example", "itemId": 1, "isodate": "2025-01-01"},
        {"softwareVersionBundleId": "com.other.app", "itemName": "Other", "isodate": "2025-02-01"}]))
    (mvt / "calls.json").write_text(json.dumps([{"isodate": "2025-12-06 10:00:00", "number": "123", "duration": 61}]))
    (mvt / "info.json").write_text(json.dumps({"mvt_version": "test", "ioc_files": []}))
    return c


def test_analysis_end_to_end(case):
    from iflab.analysis import run_analysis
    from iflab.report import build_report
    from iflab.pipeline import manifest_readable
    assert manifest_readable(case.backup_dir)
    case.meta["decrypted_path"] = str(case.backup_dir)
    case.save()
    stats = run_analysis(case, log=lambda m: None)
    assert stats["files"] == 4
    assert stats["workouts"] == 1 and stats["routes"] == 1
    assert stats["apps"] == 2
    assert stats["calls"] == 1
    assert stats["sessions"] == 2
    con = case.db()
    assert con.execute("select store from apps where bundle='com.other.app'").fetchone()[0].startswith("Not from")
    titles = [r[0] for r in con.execute("select title from findings")]
    assert any("not installed from the App Store" in t for t in titles)
    assert con.execute("select count(*) from daily").fetchone()[0] >= 1
    w = con.execute("select activity, km, route_id from workouts").fetchone()
    assert (w[0], w[1], w[2]) == ("Walking", 1.0, 7)
    r = con.execute("select points, round(km, 2) from routes").fetchone()
    assert r[0] == 3 and 1.0 < r[1] < 1.2     # 0.01 deg latitude ~ 1.11 km
    assert build_report(case).exists()
    from iflab.web.app import app
    cl = app.test_client()
    assert b"<trkpt" in cl.get(f"/case/{case.id}/routes.gpx", base_url="http://127.0.0.1:8765").data
    assert cl.get(f"/case/{case.id}/map", base_url="http://127.0.0.1:8765").status_code == 200


def test_time_parsing():
    from iflab.analysis.common import to_utc
    assert to_utc(1765000000).year == 2025
    assert to_utc(1765000000000).year == 2025          # ms
    assert to_utc(786000000, "apple").year == 2025     # Apple epoch
    assert to_utc("2025-12-06T10:00:00Z").hour == 10
    assert to_utc("") is None


def test_web_security(case):
    from iflab.web.app import app
    cl = app.test_client()
    assert cl.get("/", base_url="http://evil.example").status_code == 403        # DNS rebinding
    assert cl.get("/", base_url="http://127.0.0.1:8765").status_code == 200
    assert cl.post(f"/case/{case.id}/delete", data={"confirm": case.id},
                   base_url="http://127.0.0.1:8765").status_code == 400         # CSRF
    assert cl.get(f"/case/{case.id}/logs/view?f=../../etc/passwd",
                  base_url="http://127.0.0.1:8765").status_code == 404           # traversal
    assert cl.get("/case/..%2F..%2Fetc", base_url="http://127.0.0.1:8765").status_code == 404


def _sysdiagnose_archive(dest: Path) -> Path:
    """A minimal sysdiagnose: power log with app run time + app state + screen, shutdown.log, install log, ps.txt."""
    import tarfile
    root = dest / "build" / "sysdiagnose_2025.12.06_12-00-00+0000_iPhone-OS_iPhone_23A1"
    (root / "logs/powerlogs").mkdir(parents=True)
    (root / "system_logs.logarchive").mkdir()
    (root / "logs/MobileInstallation").mkdir(parents=True)
    t0 = 1765008000  # 2025-12-06 08:00 UTC
    pl = sqlite3.connect(root / "logs/powerlogs/powerlog_2025-12-06_12-00_ABC.PLSQL")
    pl.executescript("""
      create table PLAppTimeService_Aggregate_AppRunTime(ID INTEGER PRIMARY KEY, timestamp REAL, BundleID TEXT,
        ScreenOnTime REAL, BackgroundTime REAL, timeInterval REAL);
      create table PLApplicationAgent_EventForward_Application(ID INTEGER PRIMARY KEY, timestamp REAL,
        Identifier TEXT, State INTEGER);
      create table PLScreenStateAgent_EventForward_ScreenState(ID INTEGER PRIMARY KEY, timestamp REAL, ScreenState INTEGER);
      create table PLBatteryAgent_EventBackward_Battery(ID INTEGER PRIMARY KEY, timestamp REAL, Level REAL, IsCharging INTEGER);
    """)
    pl.executemany("insert into PLAppTimeService_Aggregate_AppRunTime(timestamp, BundleID, ScreenOnTime, BackgroundTime, "
                   "timeInterval) values (?,?,?,?,?)",
                   [(t0, "com.example.app", 600, 30, 3600), (t0 + 3600, "com.example.app", 300, 0, 3600),
                    (t0, "com.apple.mobilesafari", 120, 0, 3600),
                    (t0, "com.example.app", 900, 30, 86400),            # daily roll-up of the same day: ignored
                    (t0 - 5 * 86400, "com.example.app", 1800, 0, 86400)])  # older day: only a roll-up -> used
    pl.executemany("insert into PLApplicationAgent_EventForward_Application(timestamp, Identifier, State) values (?,?,?)",
                   [(t0 + 10, "com.example.app", 8), (t0 + 130, "com.apple.mobilesafari", 8)])
    pl.executemany("insert into PLScreenStateAgent_EventForward_ScreenState(timestamp, ScreenState) values (?,?)",
                   [(t0, 1), (t0 + 250, 0)])
    pl.execute("insert into PLBatteryAgent_EventBackward_Battery(timestamp, Level, IsCharging) values (?,?,?)", (t0, 80, 0))
    pl.commit()
    pl.close()
    (root / "system_logs.logarchive/Extra").mkdir()
    (root / "system_logs.logarchive/Extra/._shutdown.0.log").write_bytes(b"\x00\x05\x16\x07 AppleDouble junk")
    (root / "system_logs.logarchive/Extra/shutdown.0.log").write_text(
        "After 0.5s, these clients are still here:\n"
        "\t\tremaining client pid: 101 (/usr/libexec/backboardd)\n"
        "\t\tremaining client pid: 666 (/private/var/db/com.apple.xpc.roleaccountd.staging/evil)\n"
        f"SIGTERM: [{t0 + 5000}] All buffers flushed\n")
    (root / "logs/MobileInstallation/mobile_installation.log.0").write_text(
        "Sat Dec  6 09:00:00 2025 [1] <Notice>: Install Successful for (Placeholder:com.example.app); Staging: 0.1s\n"
        "Sat Dec  6 10:00:00 2025 [1] <Notice>: Uninstalling identifier com.gone.app\n")
    (root / "ps.txt").write_text("USER  PID  COMMAND\nroot  1  /sbin/launchd\nmobile  77  /private/var/tmp/x\n")
    out = dest / "sysdiagnose_2025.12.06_12-00-00+0000_iPhone-OS_iPhone_23A1.tar.gz"
    with tarfile.open(out, "w:gz") as t:
        t.add(root, arcname=root.name)
    return out


def test_sysdiagnose(case, tmp_path):
    from iflab.analysis import run_analysis
    from iflab.web.app import app
    case.meta["decrypted_path"] = str(case.backup_dir)
    case.save()
    sd = case.path / "sysdiagnose"
    sd.mkdir()
    _sysdiagnose_archive(tmp_path).rename(sd / "sysdiagnose_2025.12.06_12-00-00+0000_iPhone-OS_iPhone_23A1.tar.gz")
    stats = run_analysis(case, log=lambda m: None)
    con = sqlite3.connect(case.db_path)
    assert stats["sd_app_usage"] == 4        # 3 hourly rows + 1 roll-up for the older day
    assert con.execute("select sum(screen_s) from sd_app_usage where bundle='com.example.app' "
                       "and day='2025-12-06'").fetchone()[0] == 900
    assert con.execute("select period, hour from sd_app_usage where day='2025-12-01'").fetchone() == ("day", None)
    assert con.execute("select screen_min from app_daily where app='Example' and day='2025-12-06'").fetchone()[0] == 15
    assert con.execute("select round(screen_min) from daily where day='2025-12-06'").fetchone()[0] == 17
    assert con.execute("select count(*) from sd_foreground").fetchone()[0] == 2
    assert con.execute("select flag from sd_shutdown where pid=666").fetchone()[0] == 2
    assert con.execute("select flag from sd_shutdown where pid=101").fetchone()[0] == 0
    assert con.execute("select count(*) from sd_installs").fetchone()[0] == 2
    assert con.execute("select count(*) from sd_processes where flag=1").fetchone()[0] == 1
    assert con.execute("select count(*) from findings where severity='critical' and module='sysdiagnose'").fetchone()[0] == 1
    cl = app.test_client()
    for page in ("screentime", "screentime?day=2025-12-06", "security", "manage"):
        assert cl.get(f"/case/{case.id}/{page}", base_url="http://127.0.0.1:8765").status_code == 200, page


def test_custody_chain_and_verify(case):
    from iflab import custody
    custody.custody(case, "test", "first")
    custody.custody(case, "test", "second")
    p = case.path / "evidence" / "custody.jsonl"
    assert custody.verify_chain(p) == (True, -1)
    ev = custody.hash_evidence(case, log=lambda m: None)
    assert ev["files"] >= 2 and len(ev["hashes_csv_sha256"]) == 64
    assert custody.verify_evidence(case, log=lambda m: None)["ok"]
    (case.backup_dir / "Manifest.db").write_bytes(b"tampered")
    r = custody.verify_evidence(case, log=lambda m: None)
    assert not r["ok"] and "Manifest.db" in r["changed"]
    lines = p.read_text().splitlines()
    lines[1] = lines[1].replace("first", "edited")
    p.write_text("\n".join(lines) + "\n")
    assert custody.verify_chain(p)[0] is False


def test_keychain_decrypt(tmp_path):
    import os
    import plistlib
    import struct
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.keywrap import aes_key_wrap
    from iflab import keychain
    class_key = os.urandom(32)

    def item(clas, attrs):
        k = os.urandom(32)
        wrapped = aes_key_wrap(class_key, k)
        enc = Cipher(algorithms.AES(k), modes.CTR(b"\x00" * 15 + b"\x01")).encryptor()
        ct = enc.update(keychain.der_encode_pairs(attrs)) + enc.finalize()
        return {"v_Data": struct.pack("<LLL", 3, clas, len(wrapped)) + wrapped + ct + b"\x00" * 16,
                "v_PersistentRef": b"x"}
    data = {"genp": [item(7, {"svce": "AirPort", "acct": "HomeWiFi", "agrp": "apple", "v_Data": b"s3cret!"}),
                     item(10, {"svce": "x"})],
            "inet": [item(6, {"srvr": "example.com", "acct": "me@example.com", "v_Data": b"pw"})]}
    src = tmp_path / "kc.plist"
    src.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
    out = tmp_path / "kc.db"
    st = keychain.decrypt_keychain(src, {6: class_key, 7: class_key}, out, store_secrets=False, log=lambda m: None)
    assert st == {"total": 3, "decrypted": 2, "device_only": 1, "failed": 0}
    con = sqlite3.connect(out)
    assert con.execute("select account, secret, secret_len from keychain where service='AirPort'").fetchone() == ("HomeWiFi", "", 7)
    keychain.decrypt_keychain(src, {6: class_key, 7: class_key}, out, store_secrets=True, log=lambda m: None)
    assert sqlite3.connect(out).execute("select secret from keychain where server='example.com'").fetchone()[0] == "pw"


def test_carving_finds_deleted_row(tmp_path):
    from iflab.analysis.recover import carve_db
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("pragma secure_delete=off")
    con.execute("create table m(id integer primary key, text text)")
    con.executemany("insert into m(text) values (?)", [(f"keep message number {i}",) for i in range(50)])
    con.execute("insert into m(text) values ('meet me at the old bridge at 9')")
    con.execute("insert into m(text) values ('call +15555550123 tomorrow')")
    con.commit()
    con.execute("delete from m where text like 'meet%' or text like 'call%'")
    con.commit()
    con.close()
    stats, found = carve_db(db)
    texts = [f[4] for f in found]
    assert any("old bridge" in t for t in texts)
    assert stats["regions"] >= 1


def test_pdf_and_note_text():
    import gzip
    from iflab.analysis.personal import note_text
    from iflab.pdf import PDF

    def ld(field, payload):
        return bytes([(field << 3) | 2, len(payload)]) + payload
    blob = gzip.compress(ld(2, ld(3, ld(2, "Shopping list\nmilk".encode()))))
    assert note_text(blob) == "Shopping list\nmilk"
    p = PDF("t")
    p.h1("Title")
    p.table(["a", "b"], [("x" * 300, "y")] * 120)
    out = p.output()
    assert out.startswith(b"%PDF-1.4") and out.rstrip().endswith(b"%%EOF") and b"/Count" in out


def test_new_pages(case):
    from iflab import bookmarks
    from iflab.analysis import run_analysis
    from iflab.web.app import app
    case.meta["decrypted_path"] = str(case.backup_dir)
    case.save()
    run_analysis(case, log=lambda m: None)
    cl = app.test_client()
    base = "http://127.0.0.1:8765"
    assert cl.get(f"/case/{case.id}", base_url=base).status_code == 200          # overview
    for page in ("manage", "security", "evidence", "search?q=Example", "search?q=Ex&in=apps", "bookmarks", "photos", "people",
                 "connections", "keychain", "notes", "notes?tab=calendar", "recovered", "artifacts", "databases", "map",
                 "api/photos", "report", "export/bookmarks.csv"):
        r = cl.get(f"/case/{case.id}/{page}", base_url=base)
        assert r.status_code == 200, page
        r.close()
    import re
    tok = re.search(rb'name="csrf" content="([^"]+)"', cl.get(f"/case/{case.id}/bookmarks", base_url=base).data).group(1).decode()
    # the PDF is never built by a GET (that would write a custody entry): GET redirects until it is built by POST
    assert cl.get(f"/case/{case.id}/report.pdf", base_url=base).status_code == 302
    built = cl.post(f"/case/{case.id}/report.pdf/build", base_url=base, data={"_csrf": tok})
    assert built.status_code == 200 and built.data.startswith(b"%PDF")
    built.close()
    got = cl.get(f"/case/{case.id}/report.pdf", base_url=base)
    assert got.status_code == 200
    got.close()
    r = cl.post(f"/case/{case.id}/bookmark", base_url=base, data={"_csrf": tok, "kind": "event", "ref": "x",
                                                                   "title": "T", "next": f"/case/{case.id}/search"})
    assert r.status_code == 302 and ("event", "x") in bookmarks.keys(case)
    assert b"T" in cl.get(f"/case/{case.id}/bookmarks", base_url=base).data
    assert (case.path / "evidence" / "audit.jsonl").exists()
    # evidence download allow-list
    assert cl.get(f"/case/{case.id}/evidence/case.db", base_url=base).status_code == 404
    assert cl.get(f"/case/{case.id}/exports/..%2F..%2Fcase.json", base_url=base).status_code == 404


def test_storage_cleanup_and_case_delete(case):
    import re
    from iflab import cases, custody
    from iflab.web.app import app
    (case.path / "ileapp" / "run").mkdir(parents=True)
    (case.path / "ileapp" / "run" / "x.tsv").write_text("a\tb\n1\t2\n")
    outside = case.path.parent.parent / "outside-secret.txt"
    outside.write_text("keep me")
    (case.path / "keychain.db").symlink_to(outside)          # a link must never let deletion escape the case
    st = {s["key"]: s for s in cases.storage(case)}
    assert st["ileapp"]["exists"] and st["ileapp"]["bytes"] > 0 and not st["decrypted"]["exists"]
    cl = app.test_client()
    base = "http://127.0.0.1:8765"
    page = cl.get(f"/case/{case.id}/manage", base_url=base)
    assert page.status_code == 200 and b"Storage &amp; cleanup" in page.data
    tok = re.search(rb'name="csrf" content="([^"]+)"', page.data).group(1).decode()
    # wrong confirmation is refused
    assert cl.post(f"/case/{case.id}/storage/ileapp/delete", base_url=base, data={"_csrf": tok, "confirm": "no"}).status_code == 400
    assert cl.post(f"/case/{case.id}/storage/../delete", base_url=base, data={"_csrf": tok, "confirm": "DELETE"}).status_code in (404, 405)
    r = cl.post(f"/case/{case.id}/storage/ileapp/delete", base_url=base, data={"_csrf": tok, "confirm": "DELETE"})
    assert r.status_code == 302 and not (case.path / "ileapp").exists()
    cl.post(f"/case/{case.id}/storage/keychain/delete", base_url=base, data={"_csrf": tok, "confirm": "DELETE"})
    assert outside.read_text() == "keep me" and not (case.path / "keychain.db").is_symlink()
    assert any(e["action"] == "deleted" for e in custody.custody_log(case))
    # edit details -> custody entry
    cl.post(f"/case/{case.id}/details", base_url=base, data={"_csrf": tok, "name": "Renamed", "examiner": "E", "notes": ""})
    assert cases.Case(case.id).meta["name"] == "Renamed"
    assert any(e["action"] == "details edited" for e in custody.custody_log(case))
    # dashboard lists it; deleting the case needs the case ID (not just DELETE); the outside file survives
    assert b"Renamed" in cl.get("/", base_url=base).data
    assert cl.post(f"/case/{case.id}/delete", base_url=base, data={"_csrf": tok, "confirm": ""}).status_code == 400
    assert cl.post(f"/case/{case.id}/delete", base_url=base, data={"_csrf": tok, "confirm": "DELETE"}).status_code == 400
    r = cl.post(f"/case/{case.id}/delete", base_url=base, data={"_csrf": tok, "confirm": case.id})
    assert r.status_code == 302 and not case.path.exists() and outside.exists()
    assert "deleted" in cl.get("/", base_url=base).get_data(as_text=True)     # flash message shown once
    # the deletion survives in the data folder's own (hash-chained) deletion log
    log = custody.deletion_log()
    assert [e["status"] for e in log] == ["started", "deleted"] and log[-1]["case_id"] == case.id
    assert custody.verify_chain(custody.deletions_path()) == (True, -1)
    assert cl.get("/deletions", base_url=base).status_code == 200



def _token(cl, url):
    import re
    page = cl.get(url, base_url="http://127.0.0.1:8765")
    return re.search(rb'name="csrf" content="([^"]+)"', page.data).group(1).decode()


def test_busy_case_refuses_deletes_and_second_job(case):
    import threading
    from iflab import cases
    from iflab.jobs import MANAGER, Job, JobBusy
    from iflab.web.app import app
    base = "http://127.0.0.1:8765"
    (case.path / "ileapp").mkdir()
    (case.path / "decrypted").mkdir()
    (case.path / "keychain.db").write_text("kc")
    case.meta["decrypted_path"] = str(case.backup_dir)
    case.save()
    gate = threading.Event()
    job = MANAGER.start(Job("hold", case.id, ["Wait"]), lambda j: gate.wait(10))
    try:
        assert MANAGER.busy(case.id)
        with pytest.raises(ValueError):                    # the deletion reservation itself re-checks for jobs
            with cases._Deleting(case.id):
                pass
        with pytest.raises(JobBusy):                       # a second job on the same case is refused
            MANAGER.start(Job("second", case.id, ["x"]), lambda j: None)
        cl = app.test_client()
        tok = _token(cl, f"/case/{case.id}/manage")
        for url, word in ((f"/case/{case.id}/storage/ileapp/delete", "DELETE"), (f"/case/{case.id}/delete-decrypted", "DELETE"),
                          (f"/case/{case.id}/keychain/forget", "DELETE"), (f"/case/{case.id}/delete", case.id)):
            r = cl.post(url, base_url=base, data={"_csrf": tok, "confirm": word})
            assert r.status_code == 302, url
            assert "/jobs/" not in r.headers["Location"], url          # refused, no job started
        # nothing was deleted by any of the four refused requests
        for part in ("ileapp", "decrypted", "keychain.db"):
            assert (case.path / part).exists(), part
        assert case.path.exists()
        # a job-starting route explains instead of failing
        r = cl.post(f"/case/{case.id}/reanalyze", base_url=base, data={"_csrf": tok})
        assert r.status_code == 302 and f"/jobs/{job.id}" in r.headers["Location"]
    finally:
        gate.set()
    for _ in range(100):
        if job.state != "running":
            break
        import time
        time.sleep(0.02)
    assert not MANAGER.busy(case.id)
    # deleting marks the case busy for jobs
    with cases._Deleting(case.id):
        with pytest.raises(JobBusy):
            MANAGER.start(Job("during delete", case.id, ["x"]), lambda j: None)


def test_component_deletes_and_original_evidence_guard(case, tmp_path):
    from iflab import cases, custody
    from iflab.web.app import app
    base = "http://127.0.0.1:8765"
    (case.path / "decrypted").mkdir()
    (case.path / "decrypted" / "f").write_text("x" * 100)
    (case.path / "backup").mkdir()
    (case.path / "case.db").write_text("db")
    case.meta["analyzed"] = True
    case.save()
    cl = app.test_client()
    tok = _token(cl, f"/case/{case.id}/manage")
    assert cl.post(f"/case/{case.id}/storage/nope/delete", base_url=base, data={"_csrf": tok, "confirm": "DELETE"}).status_code == 404
    # the original backup needs the case ID
    assert cl.post(f"/case/{case.id}/storage/backup/delete", base_url=base, data={"_csrf": tok, "confirm": "DELETE"}).status_code == 400
    assert cl.post(f"/case/{case.id}/storage/backup/delete", base_url=base, data={"_csrf": tok, "confirm": case.id}).status_code == 302
    assert not (case.path / "backup").exists()
    # legacy delete-decrypted route goes through the same logged path
    assert cl.post(f"/case/{case.id}/delete-decrypted", base_url=base, data={"_csrf": tok, "confirm": "DELETE"}).status_code == 302
    assert not (case.path / "decrypted").exists()
    assert cases.delete_decrypted(cases.Case(case.id)) is False          # nothing left to delete
    # deleting the analysis database resets the analyzed flag
    assert cases.Case(case.id).analyzed                       # analyzed before...
    cases.delete_component(cases.Case(case.id), "analysis")
    assert not cases.Case(case.id).analyzed and cases.Case(case.id).meta["analyzed"] is False   # ...and reset after
    actions = [e["action"] for e in custody.custody_log(case)]
    assert actions.count("deletion started") >= 3 and actions.count("deleted") >= 3
    # a symlinked component directory: only the link goes, the target stays
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("k")
    (case.path / "ileapp").symlink_to(target, target_is_directory=True)
    cases.delete_component(cases.Case(case.id), "ileapp")
    assert (target / "keep").exists() and not (case.path / "ileapp").exists()


def test_custody_truncation_and_missing_log_detected(case):
    from iflab import custody
    for i in range(3):
        custody.custody(case, "t", str(i))
    p = case.path / "evidence" / "custody.jsonl"
    assert custody.verify_chain(p)[0]
    lines = p.read_text().splitlines()
    p.write_text("\n".join(lines[:-1]) + "\n")                 # cut the last entry off
    assert custody.verify_chain(p)[0] is False
    p.unlink()                                                   # delete the whole log
    assert custody.verify_chain(p)[0] is False


def test_case_save_merges_concurrent_edits(case):
    from iflab import cases
    job_view = cases.Case(case.id)                 # e.g. a long-running job's copy
    gui = cases.Case(case.id)
    gui.meta["name"] = "Edited in GUI"
    gui.save()
    job_view.meta["analyzed"] = True               # the job saves later, with its stale copy
    job_view.save()
    fresh = cases.Case(case.id)
    assert fresh.meta["name"] == "Edited in GUI" and fresh.meta["analyzed"] is True


def test_robustness_helpers():
    from datetime import datetime
    from iflab import keychain
    from iflab.analysis.common import Ctx
    from iflab.analysis.recover import carve_regions
    assert keychain.decrypt_item(b"", {})[2].startswith("malformed")
    assert keychain.decrypt_item(b"\x07\x00\x00\x00" * 3, {})[2].startswith("unsupported")
    assert keychain._date(datetime(2025, 1, 1, 12, 0, 0)) == "2025-01-01 12:00:00"   # naive = UTC, not local
    import sqlite3 as _sq
    import tempfile
    with tempfile.TemporaryDirectory() as d:                 # a real db carves fine; page size 0 is rejected
        db = Path(d) / "t.db"
        c = _sq.connect(db)
        c.execute("pragma secure_delete=off")
        c.execute("create table t(x)")
        c.executemany("insert into t values (?)", [("row %d" % i,) for i in range(200)])
        c.commit()
        c.execute("delete from t")
        c.commit()
        c.close()
        good = db.read_bytes()
    assert carve_regions(good)
    bad = bytearray(good)
    bad[16:18] = (0).to_bytes(2, "big")
    assert carve_regions(bytes(bad)) == []
    from datetime import timedelta, timezone

    class _C:            # the "too far in the future" limit is evaluated per analysis run, not at import
        meta = {"timezone": "UTC"}
        decrypted_dir = mvt_dir = None
    ctx = Ctx(_C(), None, print)
    assert ctx.now_limit > datetime.now(timezone.utc) + timedelta(days=1)


def test_search_treats_wildcards_literally(case):
    from iflab.analysis import run_analysis
    from iflab.web.app import app
    case.meta["decrypted_path"] = str(case.backup_dir)
    case.save()
    run_analysis(case, log=lambda m: None)
    cl = app.test_client()
    base = "http://127.0.0.1:8765"
    page = cl.get(f"/case/{case.id}/search?q=__", base_url=base).get_data(as_text=True)
    assert "0 matches for" in page            # unescaped, "__" would match every 2+ character value
    page = cl.get(f"/case/{case.id}/search?q=com.example", base_url=base).get_data(as_text=True)
    assert "0 matches for" not in page and "matches for" in page          # positive control
    from iflab.web.app import esc_like
    assert esc_like("50%_a\\b") == "50\\%\\_a\\\\b"
    r = cl.get(f"/case/{case.id}/timeline?page=99999999999999999999", base_url=base)
    assert r.status_code == 200


def test_steps_can_run_side_by_side(case):
    import threading
    from iflab.jobs import Job
    j = Job("t", "", ["a", "b"])
    both = threading.Barrier(2, timeout=5)          # breaks unless both branches run at the same time

    def step(name, pct):
        j.begin(name)
        both.wait()
        j.progress = pct
        both.wait()
        assert j.progress == pct                    # each thread sees its own step
        j.finish(name)
    j.together(lambda: step("a", 10), lambda: step("b", 70))
    assert [s["status"] for s in j.steps] == ["done", "done"] and j.overall == 100


def test_failing_branch_stops_the_other(case):
    import time
    from iflab.jobs import Job
    j = Job("t", "", ["a", "b"])

    def bad():
        j.begin("a")
        time.sleep(0.2)
        raise RuntimeError("wrong password")

    def slow():
        j.begin("b")
        j.run(["sleep", "30"])
    t = time.time()
    with pytest.raises(RuntimeError, match="wrong password"):
        j.together(bad, slow)
    assert time.time() - t < 5


def test_previous_backup_needs_same_phone_and_hashes(case, monkeypatch):
    from iflab import cases, custody, pipeline
    c = cases.create("Old", "", "", "device", udid="A" * 24)
    p = c.backup_root / ("A" * 24)
    p.mkdir(parents=True)
    for n in ("Manifest.db", "Status.plist"):
        (p / n).write_bytes(b"x")
    assert pipeline.previous_backup("A" * 24) is None          # not hashed yet: not a trustworthy base
    monkeypatch.setattr(custody, "evidence_summary", lambda c: {"hashes_csv_sha256": "f"})
    assert pipeline.previous_backup("A" * 24)[0].id == c.id
    assert pipeline.previous_backup("B" * 24) is None
    assert pipeline.previous_backup("A" * 24, exclude=c.id) is None


def test_activity_api(case):
    from iflab.analysis import run_analysis
    from iflab.web.app import app
    case.meta["decrypted_path"] = str(case.backup_dir)
    case.save()
    run_analysis(case, log=lambda s: None)
    case.meta["analyzed"] = True
    case.save()
    r = app.test_client().get(f"/case/{case.id}/api/activity").get_json()
    assert r["days"] and len(r["grid"]) == len(r["days"]) and all(len(g) == 24 for g in r["grid"])
    assert r["days"] == sorted(r["days"]) and sum(map(sum, r["grid"])) > 0


# ------------------------------------------------------------------ older phones, other sources, hashing, artifacts
def _old_backup(root: Path, password: str = ""):
    """A synthetic iOS 4-9 backup (Manifest.mbdb), optionally encrypted the way those versions did it."""
    import struct
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.keywrap import aes_key_wrap
    root.mkdir()
    db = root.parent / "call_history.db"
    con = sqlite3.connect(db)
    con.execute("create table call (ROWID integer primary key, address text, date integer, duration integer, flags integer, id integer)")
    con.execute("insert into call values (1, '+15555550123', 1300000000, 65, 5, -1)")
    con.commit()
    con.close()
    files = {("WirelessDomain", "Library/CallHistory/call_history.db"): db.read_bytes(),
             ("HomeDomain", "Library/Preferences/com.example.plist"): plistlib.dumps({"answer": 42})}
    class_key, file_key, salt = b"C" * 32, b"F" * 32, b"S" * 20
    tlv = lambda t, v: t + struct.pack(">L", len(v)) + v
    n = lambda x: struct.pack(">L", x)
    manifest = {"IsEncrypted": bool(password)}
    if password:
        kek = hashlib.pbkdf2_hmac("sha1", password.encode(), salt, 100, 32)
        manifest["BackupKeyBag"] = (tlv(b"VERS", n(3)) + tlv(b"TYPE", n(1)) + tlv(b"UUID", b"U" * 16) + tlv(b"WRAP", n(1)) + tlv(b"SALT", salt) + tlv(b"ITER", n(100))
                                    + tlv(b"UUID", b"V" * 16) + tlv(b"CLAS", n(3)) + tlv(b"WRAP", n(2)) + tlv(b"WPKY", aes_key_wrap(kek, class_key)))
    (root / "Manifest.plist").write_bytes(plistlib.dumps(manifest))
    text = lambda b: struct.pack(">H", len(b)) + b if b else b"\xff\xff"
    out = b"mbdb\x05\x00"
    for (dom, rel), data in files.items():
        wrapped = struct.pack("<L", 3) + aes_key_wrap(class_key, file_key) if password else b""
        out += text(dom.encode()) + text(rel.encode()) + text(b"") + text(hashlib.sha1(data).digest()) + text(wrapped)
        out += struct.pack(">HQLLLLLQBB", 0o100644, 1, 501, 501, 1300000000, 1300000000, 1300000000, len(data), 3, 0)
        if password:
            pad = 16 - len(data) % 16
            enc = Cipher(algorithms.AES(file_key), modes.CBC(b"\0" * 16)).encryptor()
            data = enc.update(data + bytes([pad]) * pad) + enc.finalize()
        (root / hashlib.sha1(f"{dom}-{rel}".encode()).hexdigest()).write_bytes(data)
    (root / "Manifest.mbdb").write_bytes(out)


def _import(tmp_path, monkeypatch, src, password=""):
    """Runs the import pipeline without mvt and returns the case."""
    from iflab import cases, config, custody, pipeline
    from iflab.jobs import Job
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "cases2")
    monkeypatch.setattr(pipeline, "_scan", lambda job, case: job.skip("Spyware scan (mvt)", "test"))
    c = cases.create("Old phone", "", "", "import", backup_path=str(src), timezone="UTC")
    j = Job("t", c.id, pipeline.IMPORT_STEPS)
    pipeline.import_backup(j, c, password, {"update_iocs": False})
    assert custody.verify_chain(c.path / "evidence" / "custody.jsonl")[0]
    return cases.Case(c.id)


@pytest.mark.parametrize("password", ["", "secret"])
def test_ios4_to_9_backup(tmp_path, monkeypatch, password):
    from iflab import custody, sources
    src = tmp_path / "old"
    _old_backup(src, password)
    before = {p.name: p.read_bytes() for p in src.iterdir()}
    if password:
        with pytest.raises(sources.SourceError, match="wrong backup password"):
            sources.convert_old_backup(src, tmp_path / "x", "nope", log=lambda s: None)
    c = _import(tmp_path, monkeypatch, src, password)
    con = sqlite3.connect(c.path / "artifacts.db")
    r = con.execute("select c0, c2, c5, c7 from a_calls").fetchone()
    assert r == ("2011-03-13 07:06:40", "Outgoing", "+15555550123", 65)
    w = custody.evidence_summary(c)["working_copy"]
    assert (w["files"], w["phone_match"], w["phone_differs"]) == (2, 2, 0)      # checksums from the old manifest
    assert {p.name: p.read_bytes() for p in src.iterdir()} == before            # the source is only read


@pytest.mark.parametrize("kind", ["zip", "tar.gz", "folder"])
def test_file_system_image(tmp_path, monkeypatch, kind):
    import shutil
    root = tmp_path / "dump" / "private" / "var"
    app = root / "mobile/Containers/Data/Application/11111111-2222-3333-4444-555555555555"
    for p, data in ((root / "mobile/Library/SMS/x", b"1"), (app / ".com.apple.mobile_container_manager.metadata.plist", plistlib.dumps({"MCMMetadataIdentifier": "com.example.chat"})),
                    (root / "mobile/Library/Preferences/a.plist", plistlib.dumps({"k": "v"}))):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    db = app / "Documents/chat.db"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("create table messages (id integer, sender text, text text, created_at real)")
    con.execute("insert into messages values (1, 'Ann', 'hello there', 1700000000)")
    con.commit()
    con.close()
    src = tmp_path / "dump"
    if kind != "folder":
        src = Path(shutil.make_archive(str(tmp_path / "image"), {"zip": "zip", "tar.gz": "gztar"}[kind], tmp_path / "dump"))
    c = _import(tmp_path, monkeypatch, src)
    con = sqlite3.connect(c.path / "artifacts.db")
    assert con.execute("select app from files where path = 'Documents/chat.db'").fetchone()[0] == "com.example.chat"
    assert con.execute("select c0, c2, c3 from a_any_messages").fetchall() == [("2023-11-14 22:13:20", "hello there", "Ann")]


def test_wal_rows_are_read_and_copy_stays_untouched(tmp_path, monkeypatch):
    """Rows that exist only in a database's write-ahead log must be found, without writing to the working copy."""
    from iflab import custody
    live = tmp_path / "live.db"
    con = sqlite3.connect(live)
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.execute("create table messages (sender text, body text, date real)")
    con.execute("insert into messages values ('Bob', 'only in the log', 1700000000)")
    con.commit()
    root = tmp_path / "dump/private/var/mobile/Containers/Data/Application/com.example.wal"
    root.mkdir(parents=True)
    (root / "m.db").write_bytes(live.read_bytes())
    (root / "m.db-wal").write_bytes((tmp_path / "live.db-wal").read_bytes())
    con.close()
    c = _import(tmp_path, monkeypatch, tmp_path / "dump")
    assert sqlite3.connect(c.path / "artifacts.db").execute("select c2 from a_any_messages").fetchall() == [("only in the log",)]
    assert custody.verify_evidence(c, log=lambda s: None)["working_copy"]["changed"] == []


def test_every_layer_is_hashed_and_checked(tmp_path, monkeypatch):
    from iflab import custody
    src = tmp_path / "old"
    _old_backup(src)
    c = _import(tmp_path, monkeypatch, src)
    assert custody.verify_evidence(c, log=lambda s: None)["ok"]
    victim = next(p for p in c.decrypted_dir.rglob("*") if p.is_file() and len(p.name) == 40)
    victim.write_bytes(b"changed")
    r = custody.verify_evidence(c, log=lambda s: None)
    assert not r["ok"] and r["working_copy"]["changed"] == [victim.name] and not r["changed"]
    (c.path / "report.html").write_text("changed")
    assert "report.html" in custody.verify_evidence(c, log=lambda s: None)["results"]["changed"]


def test_artifact_pages_and_export(tmp_path, monkeypatch):
    import zipfile
    from iflab import export
    from iflab.web.app import app
    src = tmp_path / "old"
    _old_backup(src)
    c = _import(tmp_path, monkeypatch, src)
    cl, b = app.test_client(), f"/case/{c.id}"
    assert b"Call history" in cl.get(b + "/artifacts").data
    assert b"+15555550123" in cl.get(b + "/artifacts/calls?q=5555550&from=2011-03-13&to=2011-03-13&sort=0").data
    assert b"Nothing matches" in cl.get(b + "/artifacts/calls?q=zzz").data
    assert cl.get(b + "/artifacts/calls?format=csv").data.count(b"\n") == 2
    assert cl.get(b + "/artifacts/nope").status_code == 404 and cl.get(b + "/artifacts/sources%3b").status_code == 404
    fid = hashlib.sha1(b"WirelessDomain-Library/CallHistory/call_history.db").hexdigest()
    page = cl.get(f"{b}/view/{fid}?table=call").data
    assert b"2011-03-13 07:06:40" in page and cl.get(f"{b}/view/{fid}?table=nope").status_code == 404
    assert cl.get(f"{b}/view/{'0' * 40}").status_code == 404
    assert b"In all artifacts" in cl.get(b + "/search?q=5555550123").data
    r = export.build(c, log=lambda s: None)
    z = zipfile.ZipFile(c.path / "exports" / r["name"])
    sums = dict(reversed(x.split("  ", 1)) for x in z.read("SHA256SUMS.txt").decode().splitlines())
    assert "artifacts/Communication/Call history.csv" in sums
    assert all(hashlib.sha256(z.read(n)).hexdigest() == h for n, h in sums.items())
    assert cl.get(f"{b}/exports/{r['name']}").status_code == 200


def test_csv_cells_cannot_run_formulas():
    from iflab.export import safe
    assert safe("=cmd|x") == "'=cmd|x" and safe("+15555550123") == "+15555550123" and safe("@SUM(A1)") == "'@SUM(A1)" and safe(-5) == -5
