"""App sessions, crash logs and per-app message storage."""
import re
import tarfile
from pathlib import Path

from .common import Ctx, open_ro

# Apps that keep exact "time in app" intervals in their container.
SESSION_DBS = [("%time_in_app_%.db", "intervals", "start_walltime", "end_walltime")]

# Where each messaging app keeps (or doesn't keep) its messages.
MESSAGE_STORES = [
    ("SMS / iMessage", "HomeDomain", "Library/SMS/sms.db", "readable",
     "Shown in Communications > Messages."),
    ("WhatsApp", "%whatsapp%", "%ChatStorage.sqlite", "readable", "Plain WhatsApp database."),
    ("WhatsApp (iCloud-style backup)", "%", "%whatsapp%ChatStorage.sqlite.enc", "encrypted",
     "Needs the 64-digit WhatsApp end-to-end backup key. Media/Document/Thumbnail .tar archives are readable."),
    ("Messenger", "%facebook.Messenger%", "%.db", "not stored",
     "Messages are end-to-end encrypted and kept server-side / excluded from backups. Use Meta 'Download your information'."),
    ("Instagram", "%instagram%", "%.db", "not stored", "Direct messages are server-side. Use Instagram data export."),
    ("Facebook", "%com.facebook.Facebook%", "%.db", "not stored", "Only app state & time-in-app are on the phone."),
    ("Viber", "%viber%", "%.sqlite", "metadata only", "Call/event records; the chat database is excluded from backups."),
    ("Telegram", "%telegra%", "%", "not stored", "Telegram keeps chats in its cloud; local cache is encrypted."),
    ("Signal", "%signal%", "%", "not stored", "Signal excludes its database from backups by design."),
    ("Snapchat", "%picaboo%", "%", "not stored", "Snapchat excludes its data from backups."),
    ("Discord", "%hammerandchisel%", "%", "not stored", "Messages are server-side."),
]


def sessions(ctx: Ctx):
    n = 0
    for like, table, s_col, e_col in SESSION_DBS:
        for dom, rel, p in ctx.find(like, "AppDomain%"):
            app = ctx.name(dom.split("-", 1)[1])
            try:
                rows = open_ro(p).execute(f"select {s_col}, {e_col} from {table}").fetchall()
            except Exception:
                continue
            for s, e in rows:
                s, e = float(s or 0), float(e or 0)
                if s > 1e11:
                    s, e = s / 1000, e / 1000
                ts, day = ctx.local(s)
                if not ts:
                    continue
                secs = max(0.0, e - s)
                ctx.con.execute("insert into sessions values (?,?,?,?,?)", (app, ts, day, int(ts[11:13]), secs))
                ctx.con.execute("insert into app_daily(day, app, opens, session_min) values (?,?,1,?) "
                                "on conflict(day, app) do update set opens = opens + 1, "
                                "session_min = session_min + excluded.session_min", (day, app, secs / 60))
                n += 1
    ctx.log(f"   {n} measured app sessions")


def crashes(ctx: Ctx):
    folders = [ctx.case.logs_dir]
    rows = []
    for folder in folders:
        if not folder.exists():
            continue
        for p in folder.rglob("*"):
            if not p.is_file():
                continue
            m = re.search(r"(\d{4}-\d{2}-\d{2})-(\d{2})(\d{2})(\d{2})", p.name)
            if not m:
                continue
            ts = f"{m.group(1)} {m.group(2)}:{m.group(3)}:{m.group(4)}"
            proc = re.sub(r"[-_.]\d{4}-\d{2}-\d{2}.*", "", p.name)
            kind = "crash" if p.suffix == ".ips" and "Jetsam" not in p.name else "diagnostic"
            if "Jetsam" in p.name:
                kind = "low memory (Jetsam)"
            elif any(x in p.name for x in ("cpu_resource", "disk_writes", "wakeups")):
                kind = "resource usage"
            rows.append((ts, ts[:10], proc, kind, str(p.relative_to(ctx.case.path))))
    ctx.con.executemany("insert into crashes values (?,?,?,?,?)", rows)
    ctx.log(f"   {len(rows)} crash/diagnostic reports")


def _tar_count(p: Path) -> int:
    try:
        with tarfile.open(p) as t:
            return sum(1 for m in t if not m.isdir())
    except Exception:
        return -1


def message_stores(ctx: Ctx):
    for app, dom_like, path_like, status, note in MESSAGE_STORES:
        r = ctx.con.execute("select count(*), coalesce(sum(size),0) from files where domain like ? and path like ?",
                            (dom_like, path_like)).fetchone()
        dom_present = ctx.con.execute("select count(*) from files where domain like ?", (dom_like,)).fetchone()[0]
        if r[0] == 0 and dom_present == 0 and dom_like != "%":
            continue  # app not installed
        if r[0] == 0 and (dom_like == "%" or status == "readable"):
            continue
        extra = ""
        if app.startswith("WhatsApp (iCloud"):
            parts = []
            for name in ("Media", "Document", "Thumbnail", "GIFs", "Stickers"):
                total = sum(max(0, _tar_count(p)) for _, _, p in ctx.find(f"%whatsapp%/{name}%.tar"))
                if total:
                    parts.append(f"{name}: {total:,} files")
            extra = " " + ", ".join(parts) if parts else ""
        ctx.con.execute("insert into message_stores values (?,?,?,?,?,?)",
                        (app, path_like.strip("%"), status, r[0], round(r[1] / 1e6, 1), note + extra))


def run(ctx: Ctx):
    sessions(ctx)
    crashes(ctx)
    message_stores(ctx)
