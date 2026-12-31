"""Sysdiagnose: per-app screen time (power log), screen on/off, battery, notifications,
app install / uninstall history, shutdown.log spyware check (iShutdown method), process list.

A sysdiagnose is triggered on the phone (Volume Up + Volume Down + Side button) and pulled with
pymobiledevice3. Only the files we parse are extracted from the archive.
"""
import gzip
import re
import shutil
import sqlite3
import tarfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .common import Ctx

WANTED = [re.compile(p) for p in (
    r"logs/powerlogs/.*\.PLSQL(\.gz)?$", r"powerlog.*\.PLSQL(\.gz)?$",
    r"shutdown(\.\d+)?\.log$", r"/ps\.txt$", r"/ps_thread\.txt$",
    r"mobile_installation\.log[^/]*$", r"MobileInstallation/.*\.log[^/]*$",
    r"logs/SystemVersion/SystemVersion\.plist$", r"/remotectl_dumpstate\.txt$",
)]

# Paths where legitimate processes live. Anything else delaying a shutdown is suspicious.
NORMAL_PATHS = ("/System/", "/usr/", "/sbin/", "/bin/", "/Applications/", "/Developer/",
                "/private/var/containers/Bundle/Application/", "/var/containers/Bundle/Application/",
                "/private/preboot/Cryptexes/", "/System/Cryptexes/", "/private/var/staged_system_apps/",
                "/Library/Developer/", "/kernel")
SUSPICIOUS_HINTS = ("/private/var/db/", "/private/var/tmp/", "/var/tmp/", "/tmp/", "/private/var/mobile/Library/",
                    "/private/var/root/")


def _archives(case) -> list[Path]:
    d = case.path / "sysdiagnose"
    return sorted(d.glob("*.tar.gz"), key=lambda p: p.stat().st_mtime) if d.exists() else []


def _safe_extract(archive: Path, dest: Path, log) -> int:
    """Extract only the files we need, refusing absolute paths / '..' / links."""
    n = 0
    with tarfile.open(archive) as t:
        for m in t:
            if not m.isfile() or Path(m.name).name.startswith("._") or not any(w.search(m.name) for w in WANTED):
                continue
            rel = Path(m.name)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            out = dest / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with t.extractfile(m) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if out.suffix == ".gz":  # archived power logs
                plain = out.with_suffix("")
                with gzip.open(out) as g, open(plain, "wb") as dst:
                    shutil.copyfileobj(g, dst)
                out.unlink()
            n += 1
    log(f"   extracted {n} sysdiagnose files")
    return n


def _cols(con, table) -> list[str]:
    try:
        return [r[1] for r in con.execute(f"pragma table_info('{table}')")]
    except sqlite3.DatabaseError:
        return []


def _pick(cols, *names):
    low = {c.lower(): c for c in cols}
    for n in names:
        if n.lower() in low:
            return low[n.lower()]
    return None


# ------------------------------------------------------------------ power log
FOREGROUND_STATE = "8"     # PLApplicationAgent State: 8 = running in the foreground (1/2/4 = other states)


def _rows(con, tables, table, want: dict):
    """Select the wanted logical columns (first matching real column name, else NULL) from a power-log table."""
    if table not in tables:
        return []
    cols = _cols(con, table)
    sel = ", ".join(_pick(cols, *names) or "NULL" for names in want.values())
    try:
        return con.execute(f"select timestamp, {sel} from '{table}' where timestamp is not null").fetchall()
    except sqlite3.DatabaseError:
        return []


def powerlog(ctx: Ctx, files: list[Path]):
    hourly = {}                    # (hour_ts, bundle) -> [screen_s, background_s]
    daily = {}                     # (day_ts, bundle)  -> [screen_s, background_s]  (older days only keep these)
    screen_app, app_state, lock, battery = set(), set(), set(), set()
    notif = defaultdict(lambda: [0, "", ""])
    notif_rows: dict[tuple, int] = {}
    for p in files:
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        except sqlite3.DatabaseError:
            continue
        # 1) per-app screen / background time. iOS writes hourly rows AND daily roll-ups of the same time:
        #    use hourly where present, daily only for days that have no hourly rows - never both.
        for ts, app, sc, bg, iv in _rows(con, tables, "PLAppTimeService_Aggregate_AppRunTime", {
                "b": ("BundleID", "bundleID"), "s": ("ScreenOnTime",), "g": ("BackgroundTime",), "i": ("timeInterval",)}):
            if not app or sc is None:
                continue
            ts = int(float(ts))
            big = iv is not None and float(iv) > 3600 * 1.5
            # roll-ups are keyed by the phone's LOCAL date (not a UTC-midnight bucket, which shifts days in UTC±)
            k = (ctx.local(ts)[1] if big else ts // 3600 * 3600, app)
            bucket = daily if big else hourly
            cur = bucket.setdefault(k, [0.0, 0.0])
            cur[0], cur[1] = max(cur[0], float(sc or 0)), max(cur[1], float(bg or 0))   # files overlap: max, not sum
        # 2) which app is on screen (iOS 17+: ScreenState rows carry the foreground bundle id)
        for ts, app in _rows(con, tables, "PLScreenStateAgent_EventForward_ScreenState", {"b": ("bundleID", "BundleID")}):
            if app:
                screen_app.add((float(ts), app))
        for ts, app, st in _rows(con, tables, "PLApplicationAgent_EventForward_Application", {
                "b": ("Identifier", "BundleID", "bundleID"), "s": ("State", "AppState")}):
            if app:
                app_state.add((float(ts), app, str(st)))
        # 3) lock / unlock (fallback: display active, old ScreenState column)
        rows = _rows(con, tables, "PLSpringBoardAgent_EventForward_SBLock", {"l": ("Locked",)})
        if rows:
            lock.update((float(t), "locked" if v else "unlocked") for t, v in rows if v is not None)
        else:
            for t, v in _rows(con, tables, "PLDisplayAgent_EventPoint_Display", {"a": ("Active",)}) or \
                    _rows(con, tables, "PLScreenStateAgent_EventForward_ScreenState", {"s": ("ScreenState",)}):
                if v is not None:
                    lock.add((float(t), "unlocked" if int(v) else "locked"))
        # 4) battery
        for t, lv, chg in _rows(con, tables, "PLBatteryAgent_EventBackward_Battery", {
                "l": ("Level", "RawLevel", "CurrentCapacity"), "c": ("IsCharging", "ExternalConnected")}):
            if lv is not None:
                battery.add((int(float(t)) // 300 * 300, round(float(lv), 1), int(chg or 0)))
        # 5) notifications per app (aggregate table; bulletins only if notifications are missing)
        src = [("PLSpringBoardAgent_Aggregate_SBNotifications_Aggregate", ("NotificationBundleID", "BundleID")),
               ("PLSpringBoardAgent_EventPoint_SBNotifications", ("NotificationBundleID", "BundleID")),
               ("PLSpringBoardAgent_Aggregate_SBBulletins_Aggregate", ("BulletinBundleID",))]
        for table, names in src:
            rows = _rows(con, tables, table, {"b": names, "n": ("Count",)})
            for t, app, cnt in rows:
                if app:   # the same row can appear in several (overlapping) power-log files: keep it once
                    k = (table, round(float(t)), app)
                    notif_rows[k] = max(notif_rows.get(k, 0), int(cnt or 1))
            if rows:
                break

    for (_table, t, app), cnt in notif_rows.items():
        x = notif[app]
        x[0] += cnt
        loc = ctx.local(t)[0]
        if loc:
            x[1] = min(x[1], loc) if x[1] else loc
            x[2] = max(x[2], loc)

    rows, hour_sum = [], defaultdict(lambda: [0.0, 0.0])      # (local day, bundle) -> hourly totals
    hours_seen = defaultdict(set)                              # local day -> hours of the day that have hourly rows
    for (ts0, app), (sc, bg) in hourly.items():
        ts, day = ctx.local(ts0)
        if ts and (sc > 0 or bg > 0):
            rows.append((ts, day, int(ts[11:13]), ctx.name(app), app, round(sc, 1), round(bg, 1), "hour"))
            hour_sum[(day, app)][0] += sc
            hour_sum[(day, app)][1] += bg
            hours_seen[day].add(int(ts[11:13]))
    # Daily roll-ups repeat the hourly data. They are used for days without hourly rows, and on a day where the
    # hourly rows start part-way through, only the part per app the hourly rows don't already cover is added.
    # Days fully covered by hourly rows ignore the roll-up (small per-app differences would otherwise add up).
    first_hour_day = min(hours_seen) if hours_seen else None
    for (day, app), (sc, bg) in daily.items():
        if not day or (sc <= 0 and bg <= 0):
            continue
        if day not in hours_seen:
            rs, rb = sc, bg
        elif day == first_hour_day and len(hours_seen[day]) < 23:
            hs, hb = hour_sum.get((day, app), (0.0, 0.0))
            rs, rb = max(sc - hs, 0.0), max(bg - hb, 0.0)
            if rs < 60 and rb < 60:
                continue
        else:
            continue
        rows.append((day + " 00:00:00", day, None, ctx.name(app), app, round(rs, 1), round(rb, 1), "day"))
    ctx.con.executemany("insert into sd_app_usage values (?,?,?,?,?,?,?,?)", rows)

    # foreground sessions: the on-screen app holds until another app appears or the phone locks
    if screen_app:
        changes = [(t, "app", a) for t, a in screen_app]
    else:  # older iOS: app state transitions; foreground = state 8, other states only end THAT app's session
        changes = [(t, "app" if st == FOREGROUND_STATE else "leave", a) for t, a, st in app_state]
    events = sorted(changes + [(t, "lock", s) for t, s in lock], key=lambda e: e[0])
    # Only count time while the phone is unlocked: with the always-on display the lock screen keeps being
    # reported "on screen" for hours while the phone sits locked.
    sess, cur, last_app, locked = [], None, None, False
    for t, kind, val in events:
        if kind == "lock":
            if val == "locked":
                locked = True
                if cur:
                    sess.append((cur[0], t, cur[1]))
                    cur = None
            elif locked:
                locked = False
                if last_app and last_app != "com.apple.lock-screen":
                    cur = (t, last_app)
            continue
        if kind == "leave":
            if cur and cur[1] == val:                  # the foreground app itself went to the background
                sess.append((cur[0], t, cur[1]))
                cur = None
            if last_app == val:
                last_app = None
            continue
        last_app = val
        if locked or (cur and cur[1] == val):
            continue                                   # locked, or the same app reported again
        if cur:
            sess.append((cur[0], t, cur[1]))
        cur = (t, val) if val else None
    n_sess = 0
    for s0, e, app in sess:
        dur = e - s0
        if 1 <= dur < 6 * 3600:
            ts, day = ctx.local(s0)
            if ts:
                ctx.con.execute("insert into sd_foreground values (?,?,?,?,?)", (ts, day, ctx.name(app), app, dur))
                n_sess += 1
    prev = None
    for t, st in sorted(lock):
        if st != prev:
            ts, day = ctx.local(t)
            if ts:
                ctx.con.execute("insert into sd_screen values (?,?,?)", (ts, day, st))
        prev = st
    ctx.con.executemany("insert into sd_battery values (?,?,?)",
                        [(ctx.local(t)[0], lv, chg) for t, lv, chg in sorted(battery) if ctx.local(t)[0]])
    ctx.con.executemany("insert into sd_notifications values (?,?,?,?,?)",
                        [(ctx.name(a), a, n, f, l) for a, (n, f, l) in notif.items()])
    ctx.con.execute("""insert into app_daily(day, app, screen_min)
                       select day, app, sum(screen_s)/60.0 from sd_app_usage group by day, app
                       on conflict(day, app) do update set screen_min = excluded.screen_min""")
    ctx.log(f"   power log: {sum(r[7] == 'hour' for r in rows)} app-hours + {sum(r[7] == 'day' for r in rows)} "
            f"app-days (older days), {n_sess} foreground sessions, {len(lock)} lock/unlock events, "
            f"{len(battery)} battery samples, {len(notif)} apps with notifications")


# ------------------------------------------------------------------ install history
DATE_RE = re.compile(r"^(\w{3} \w{3}\s+\d+ \d\d:\d\d:\d\d(?:\.\d+)? \d{4})")
INSTALL_PATTERNS = [
    (re.compile(r"Install Successful for \(Placeholder:([\w.\-]+)\)"), "installed (placeholder)"),
    (re.compile(r"Install Successful for \(([\w.\-]+)\)"), "installed"),
    (re.compile(r"Uninstall requested by ([\w.\-]+) for identifier ([\w.\-]+)"), "uninstall requested"),
    (re.compile(r"Uninstalling identifier ([\w.\-]+)"), "uninstalled"),
    (re.compile(r"Destroying container ([\w.\-]+) "), "container destroyed"),
    (re.compile(r"Made container live for ([\w.\-]+) "), "container created"),
    (re.compile(r"Updating installed app ([\w.\-]+)"), "updated"),
]


def installs(ctx: Ctx, files: list[Path]):
    rows = set()
    for p in files:
        for line in p.read_text(errors="replace").splitlines():
            m = DATE_RE.match(line)
            if not m:
                continue
            for rx, action in INSTALL_PATTERNS:
                hit = rx.search(line)
                if hit:
                    bundle = hit.groups()[-1]
                    detail = f"requested by {hit.group(1)}" if action == "uninstall requested" else ""
                    try:
                        d = datetime.strptime(re.sub(r"\.\d+", "", m.group(1)).replace("  ", " "),
                                              "%a %b %d %H:%M:%S %Y")
                    except ValueError:
                        continue
                    # mobile_installation.log is written in the phone's local time
                    rows.add((d.strftime("%Y-%m-%d %H:%M:%S"), d.strftime("%Y-%m-%d"), action, bundle, detail))
                    break
    ctx.con.executemany("insert into sd_installs values (?,?,?,?,?,?)",
                        [(ts, day, act, ctx.name(b), b, det) for ts, day, act, b, det in sorted(rows)])
    ctx.log(f"   install log: {len(rows)} install/uninstall events")


# ------------------------------------------------------------------ shutdown.log (iShutdown method)
def _suspicious(path: str) -> bool:
    if not path.startswith("/"):
        return False
    if any(path.startswith(n) for n in NORMAL_PATHS):
        return False
    return True


def shutdown_log(ctx: Ctx, files: list[Path]):
    """shutdown.log lists processes still running when the phone reboots, then a 'SIGTERM: [epoch]' line.
    Spyware that survives until shutdown shows up here from an unusual path (Kaspersky's iShutdown method)."""
    n, reboots = 0, 0
    for p in files:
        pending: dict[tuple[int, str], None] = {}
        for line in p.read_text(errors="replace").splitlines():
            m = re.search(r"remaining client pid:\s*(\d+)\s*\((.*)\)", line)
            if m:
                pending[(int(m.group(1)), m.group(2).strip())] = None
                continue
            m = re.search(r"SIGTERM:\s*\[(\d+)\]", line)
            if m:
                ts, day = ctx.local(int(m.group(1)), "unix")
                reboots += 1
                for pid, path in pending:
                    flag = 2 if any(path.startswith(h) for h in SUSPICIOUS_HINTS) else int(_suspicious(path))
                    ctx.con.execute("insert into sd_shutdown values (?,?,?,?,?)", (ts, day, pid, path, flag))
                    n += 1
                pending = {}
    ctx.kv("sysdiag", "reboots_logged", reboots)
    ctx.log(f"   shutdown.log: {reboots} reboots, {n} processes delayed a shutdown")


# ------------------------------------------------------------------ process list
def processes(ctx: Ctx, files: list[Path]):
    for p in files[:1]:
        lines = p.read_text(errors="replace").splitlines()
        if not lines:
            return
        head = lines[0].split()
        ci = len(head) - 1  # COMMAND is the last column
        ui = head.index("USER") if "USER" in head else 0
        pi = head.index("PID") if "PID" in head else 1
        for line in lines[1:]:
            parts = line.split(None, ci)
            if len(parts) <= ci:
                continue
            cmd = parts[ci].strip()
            path = cmd.split(" ")[0]
            ctx.con.execute("insert into sd_processes values (?,?,?,?,?)",
                            (parts[pi] if pi < len(parts) else "", parts[ui], path, cmd[:500], int(_suspicious(path))))


# ------------------------------------------------------------------ entry point
def run(ctx: Ctx):
    archives = _archives(ctx.case)
    if not archives:
        ctx.log("   no sysdiagnose in this case")
        return
    archive = archives[-1]
    dest = ctx.case.path / "sysdiagnose" / "extracted"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    _safe_extract(archive, dest, ctx.log)
    m = re.search(r"sysdiagnose_(\d{4})\.(\d\d)\.(\d\d)_(\d\d)-(\d\d)-(\d\d)", archive.name)
    ctx.kv("sysdiag", "archive", archive.name)
    ctx.kv("sysdiag", "size_mb", round(archive.stat().st_size / 1e6, 1))
    if m:
        ctx.kv("sysdiag", "created", "{}-{}-{} {}:{}:{}".format(*m.groups()))
    files = [p for p in dest.rglob("*") if p.is_file()]
    pl = [p for p in files if p.suffix == ".PLSQL"]
    ctx.kv("sysdiag", "powerlog_files", len(pl))
    powerlog(ctx, pl)
    installs(ctx, [p for p in files if "mobile_installation" in p.name.lower() or "MobileInstallation" in str(p)])
    shutdown_log(ctx, [p for p in files if re.fullmatch(r"shutdown(\.\d+)?\.log", p.name)])
    processes(ctx, [p for p in files if p.name == "ps.txt"])
    _findings(ctx)
    r = ctx.con.execute("select min(ts), max(ts) from sd_app_usage").fetchone()
    if r and r[0]:
        ctx.kv("sysdiag", "screen_time_range", f"{r[0][:16]} → {r[1][:16]}")


def _findings(ctx: Ctx):
    con = ctx.con

    def add(sev, title, detail):
        con.execute("insert into findings values (?,?,?,?)", (sev, title, detail, "sysdiagnose"))

    bad = con.execute("select path, count(*) n, max(flag) f from sd_shutdown where flag > 0 group by path").fetchall()
    if bad:
        high = [p for p, n, f in bad if f == 2]
        add("critical" if high else "warning", "Unusual process delayed a reboot (shutdown.log)",
            f"{len(bad)} process path(s) outside the normal system / app folders were still running at shutdown: "
            + ", ".join(p for p, n, f in bad[:8]) + ". Known spyware (e.g. Pegasus) has shown up here.")
    elif con.execute("select count(*) from sd_shutdown").fetchone()[0]:
        add("good", "shutdown.log looks normal", "Every process that delayed a reboot ran from a system or App Store path.")
    odd = con.execute("select count(distinct path) from sd_processes where flag = 1").fetchone()[0]
    if odd:
        add("warning", "Processes running from unusual paths", f"{odd} running process path(s) outside system / app folders "
            "(see Security → sysdiagnose).")
    un = con.execute("select count(distinct bundle) from sd_installs where action like 'uninstall%'").fetchone()[0]
    if un:
        add("info", "Apps were uninstalled", f"The install log shows {un} app(s) removed — see Screen time & sysdiagnose.")
