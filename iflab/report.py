"""Standalone HTML report (single file, no external assets - open it anywhere, print to PDF)."""
import time
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import APP_NAME, __version__, bookmarks, custody

TEMPLATES = Path(__file__).parent / "web" / "templates"


def artifact_catalog(case) -> list:
    """(category, name, records, first, last) of every artifact with data, for the reports."""
    import sqlite3
    p = case.path / "artifacts.db"
    if not p.exists():
        return []
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        return con.execute("select category, name, rows, substr(first, 1, 10), substr(last, 1, 10) from catalog where rows > 0 order by category, name").fetchall()
    finally:
        con.close()


def build_report(case) -> Path:
    con = case.db()
    kv = {}
    for r in con.execute("select section, key, value from kv"):
        kv.setdefault(r["section"], {})[r["key"]] = r["value"]
    one = lambda sql: con.execute(sql).fetchone()
    data = {
        "case": case, "kv": kv, "generated": time.strftime("%Y-%m-%d %H:%M"), "APP_NAME": APP_NAME,
        "VERSION": __version__,
        "findings": con.execute("""select * from findings order by case severity when 'critical' then 0
                                   when 'warning' then 1 when 'good' then 2 else 3 end""").fetchall(),
        "apps": con.execute("select * from apps order by first_seen").fetchall(),
        "daily": con.execute("select * from daily order by day desc limit 60").fetchall(),
        "sessions": con.execute("""select app, count(*) opens, sum(seconds)/3600.0 hours, count(distinct day) days,
                                   min(day) a, max(day) b from sessions group by app""").fetchall(),
        "data": con.execute("select * from datausage order by wwan_mb + wifi_mb desc limit 20").fetchall(),
        "calls": one("select count(*) n, sum(duration)/3600.0 h, min(day) a, max(day) b from calls"),
        "msgs": one("select count(*) n, sum(from_me) sent, count(distinct chat) chats from messages"),
        "inter": con.execute("""select app, count(*) n, sum(direction='outgoing') out, sum(direction='incoming') inc
                                from interactions group by app order by n desc limit 15""").fetchall(),
        "stores": con.execute("select * from message_stores").fetchall(),
        "health": one("""select count(*) days, sum(steps) steps, sum(km) km, sum(cycling_km) cyc, sum(flights) fl,
                         min(day) a, max(day) b from health_daily"""),
        "perms": con.execute("""select service, count(*) n, group_concat(app, ', ') apps from permissions
                                where allowed=1 group by service order by n desc""").fetchall(),
        "crashes": con.execute("select process, kind, count(*) n from crashes group by process, kind "
                               "order by n desc limit 15").fetchall(),
        "alerts": con.execute("select * from alerts").fetchall(),
        "workouts": con.execute("select * from workouts order by start desc").fetchall(),
        "routes": con.execute("select * from routes order by start desc").fetchall(),
        "photos": one("select count(*) n, sum(lat is not null) gps, sum(trashed) trashed, sum(media='video') videos, "
                      "min(day) a, max(day) b from photos"),
        "people": con.execute("select * from people order by total desc limit 25").fetchall(),
        "wifi": con.execute("select * from wifi order by coalesce(nullif(joined_user,''), added) desc limit 40").fetchall(),
        "bluetooth": con.execute("select * from bluetooth order by last_seen desc").fetchall(),
        "accounts": con.execute("select * from accounts order by created").fetchall(),
        "recovered": con.execute("select * from recovered_dbs order by strings desc").fetchall(),
        "sd_apps": con.execute("select app, sum(screen_s)/3600.0 h from sd_app_usage group by app "
                               "order by h desc limit 15").fetchall(),
        "evidence": custody.evidence_summary(case),
        "custody": custody.custody_log(case),
        "bookmarks": bookmarks.all(case),
        "catalog": artifact_catalog(case),
    }
    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))
    env.filters["num"] = lambda v, nd=0: f"{float(v or 0):,.{nd}f}"
    html = env.get_template("report_standalone.html").render(**data)
    out = case.path / "report.html"
    out.write_text(html, encoding="utf-8")
    return out


def build_pdf(case) -> Path:
    """Case report as PDF: summary, evidence integrity, chain of custody, findings, tagged items."""
    from .pdf import PDF
    con = case.db()
    kv = {}
    for r in con.execute("select section, key, value from kv"):
        kv.setdefault(r["section"], {})[r["key"]] = r["value"]
    m = case.meta
    p = PDF(f"{APP_NAME} - {m.get('name', case.id)}")
    p.h1("iOS forensic case report")
    p.para(f"Generated {time.strftime('%Y-%m-%d %H:%M %Z')} with {APP_NAME} {__version__}", color=(0.4, 0.4, 0.4))
    p.h2("Case")
    p.kv([(k, str(m.get(k))) for k in ("name", "examiner", "notes", "created", "source", "device_name", "ios",
                                       "product_type", "udid", "timezone", "backup_path") if m.get(k)] +
         [("Case id", case.id)])
    ev = custody.evidence_summary(case)
    p.h2("Evidence integrity")
    if ev.get("files"):
        p.kv([("Source", ev["source"]), ("Files hashed", f"{ev['files']:,}"), ("Bytes", f"{ev['bytes']:,}"),
              ("Hash list SHA-256", ev["hashes_csv_sha256"]), ("Manifest.db SHA-256", ev.get("manifest_db_sha256", "")),
              ("Hashed at", ev["hashed_at"])])
        vp = case.path / "evidence" / "verify.json"
        if vp.exists():
            import json
            v = json.loads(vp.read_text())
            p.para(("Last verification: MATCH" if v["ok"] else "Last verification: MISMATCH") + f" ({v['verified_at']})",
                   "B", color=(0, 0.45, 0.1) if v["ok"] else (0.75, 0.1, 0.1))
    else:
        p.para("The evidence has not been hashed.")
    w = ev.get("working_copy")
    if w:
        p.kv([("Working copy", f"{w['files']:,} files, SHA-256 and MD5"), ("Working copy list SHA-256", w["csv_sha256"])] +
             ([("Checksums made by phone", f"{w['phone_match']:,} of {w['phone_match'] + w['phone_differs']:,} match")] if w["phone_match"] + w["phone_differs"] else []))
    ok, bad = custody.verify_chain(case.path / "evidence" / "custody.jsonl")
    p.h2("Chain of custody")
    p.para("Log chain intact (each entry carries the SHA-256 of the previous one)." if ok else
           f"WARNING: custody log altered at entry {bad + 1}.", "B", color=(0, 0.45, 0.1) if ok else (0.75, 0.1, 0.1))
    p.table(["Time", "Action", "Examiner", "Detail"],
            [(e.get("time", ""), e.get("action", ""), e.get("examiner", ""), e.get("detail", ""))
             for e in custody.custody_log(case)], [2.2, 1.6, 1.3, 5])
    p.h2("Findings")
    p.table(["Severity", "Finding", "Detail"],
            [(f["severity"], f["title"], f["detail"]) for f in con.execute(
                """select * from findings order by case severity when 'critical' then 0 when 'warning' then 1
                   when 'good' then 2 else 3 end""")], [1.1, 3, 6])
    p.h2("Contents at a glance")
    cnt = lambda t: con.execute(f"select count(*) from {t}").fetchone()[0]
    p.kv([(label, f"{cnt(t):,}") for label, t in (
        ("Apps", "apps"), ("Calls", "calls"), ("SMS / iMessage", "messages"), ("App interactions", "interactions"),
        ("Contacts", "contacts"), ("People communicated with", "people"), ("Photos & videos", "photos"),
        ("Notes", "notes"), ("Calendar events", "calendar"), ("Wi-Fi networks", "wifi"),
        ("Bluetooth devices", "bluetooth"), ("Accounts", "accounts"), ("Keychain items", "keychain"),
        ("Recovered strings (deleted data)", "recovered"), ("Timeline events", "events"),
        ("Workouts", "workouts"), ("Screen-time app-hours (sysdiagnose)", "sd_app_usage"))])
    p.h2("Top contacts by volume")
    p.table(["Name", "Calls", "Call min", "SMS in/out", "App msgs in/out", "First", "Last"],
            [(r["name"], r["calls"], r["call_min"], f"{r['sms_in']}/{r['sms_out']}", f"{r['app_in']}/{r['app_out']}",
              (r["first"] or "")[:10], (r["last"] or "")[:10])
             for r in con.execute("select * from people order by total desc limit 25")], [3, 1, 1, 1.3, 1.5, 1.4, 1.4])
    bm = bookmarks.all(case)
    cat = artifact_catalog(case)
    if cat:
        p.h2("Artifacts found")
        p.table(["Category", "Artifact", "Records", "From", "To"], [(c, n, f"{r:,}", a, b) for c, n, r, a, b in cat], [2, 3, 1, 1.1, 1.1])
    p.h2(f"Tagged items ({len(bm)})")
    if bm:
        p.table(["Tag", "Type", "Time", "Item", "Examiner note"],
                [(b["tag"], b["kind"], b["ts"], b["title"], b["note"]) for b in bm], [1.2, 1, 1.8, 4, 3])
    else:
        p.para("No items were bookmarked.")
    p.h2("Installed apps")
    p.table(["App", "Bundle", "First data", "Source"],
            [(a["name"], a["bundle"], (a["first_seen"] or "")[:10], a["store"]) for a in
             con.execute("select * from apps order by first_seen")], [2.5, 3.5, 1.4, 2])
    out = case.path / "report.pdf"
    out.write_bytes(p.output())
    return out
