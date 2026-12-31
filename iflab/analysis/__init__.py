"""Run every analysis module and store the results in <case>/case.db."""
import time

from . import artifacts, files, findings, health, personal, photos, recover, setup, sysdiag, timeline, usage
from .common import SCHEMA, Ctx


def artifact_engine(ctx):
    """All extractors in iflab/artifacts -> <case>/artifacts.db; dated rows also go into the timeline."""
    from .. import custody
    from ..artifacts import engine
    out = engine.run(ctx, custody.digests(ctx.case), note=ctx.note)
    ctx.kv("artifacts", "found", out["found"])
    ctx.kv("artifacts", "total", out["total"])


def run_analysis(case, log=print, progress=lambda p: None, note=lambda s: None) -> dict:
    if not case.decrypted_dir:
        raise RuntimeError("No decrypted backup for this case.")
    import os
    tmp = case.db_path.with_name(f"case.db.{os.getpid()}.{int(time.time() * 1000)}.tmp")
    tmp.unlink(missing_ok=True)
    import sqlite3
    con = sqlite3.connect(tmp)
    con.executescript(SCHEMA)
    ctx = Ctx(case, con, log)
    ctx.note = note
    t0 = time.time()
    steps = [("Indexing backup files", files.run), ("Apps, calls, messages, permissions", artifacts.run),
             ("Setup & first-use history", setup.run), ("Health & movement", health.run),
             ("Sessions, crash logs, message stores", usage.run),
             ("Sysdiagnose: screen time, power log, shutdown log", sysdiag.run),
             ("Photos library", photos.run), ("Contacts, people graph, Wi-Fi, Bluetooth, accounts, notes, calendar", personal.run),
             ("Every other artifact", artifact_engine), ("Deleted-record recovery (SQLite carving)", recover.run), ("Building timeline", timeline.run),
             ("Security findings", findings.run)]
    out = {}
    for i, (label, fn) in enumerate(steps):
        log(f" - {label}")
        note(label)
        try:
            r = fn(ctx)
            if fn is timeline.run:
                out["events"] = r
        except Exception as e:  # one broken artifact must not stop the rest
            log(f"   ! {label} failed: {e}")
        con.commit()
        progress((i + 1) / len(steps) * 100)
    for t in ("files", "apps", "calls", "messages", "interactions", "sessions", "crashes", "findings",
              "alerts", "health_daily", "web_history", "daily", "workouts", "routes", "sd_app_usage", "sd_installs", "sd_shutdown",
              "photos", "contacts", "people", "wifi", "bluetooth", "accounts", "notes", "calendar", "keychain", "recovered"):
        out[t] = con.execute(f"select count(*) from {t}").fetchone()[0]
    con.close()
    tmp.replace(case.db_path)
    log(f"   analysis finished in {time.time() - t0:.0f}s")
    return out
