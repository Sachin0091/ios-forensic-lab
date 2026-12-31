"""Index every file in the backup (Manifest.db) - the base for all other modules."""
import json
import plistlib
from collections import defaultdict

from .common import Ctx, app_of, open_ro


def category(path: str) -> str:
    p = path.lower()
    if "thumbnail" in p or "/thumbs" in p:
        return "thumbnail"
    if "/caches/" in p or "/cache/" in p or "cache.db" in p or "/tmp/" in p:
        return "cache"
    if p.endswith((".sqlite", ".sqlitedb", ".db", ".storedata", ".sqlite.enc", ".sqlite3")):
        return "database"
    if "/logs/" in p or p.endswith((".log", ".ips", ".txt")):
        return "log"
    if p.endswith(".plist"):
        return "settings"
    if p.endswith((".jpg", ".jpeg", ".png", ".heic", ".gif", ".webp")):
        return "image"
    if p.endswith((".mp4", ".mov", ".m4a", ".opus", ".aac", ".caf", ".mp3")):
        return "audio/video"
    if p.endswith((".pdf", ".doc", ".docx", ".tar", ".zip")):
        return "document/archive"
    return "other"


def _meta(blob) -> tuple[int, float | None]:
    try:
        o = plistlib.loads(blob)["$objects"][1]
        return int(o.get("Size", 0) or 0), o.get("LastModified")
    except Exception:
        return 0, None


def run(ctx: Ctx) -> int:
    src = open_ro(ctx.root / "Manifest.db")
    per = defaultdict(lambda: {"files": 0, "bytes": 0, "first": "", "last": "", "cats": defaultdict(int)})
    batch = []
    for fid, domain, rel, flags, blob in src.execute(
            "select fileID, domain, relativePath, flags, file from Files"):
        if flags != 1:  # regular files only
            continue
        size, mtime = _meta(blob)
        ts, day = ctx.local(mtime) if mtime else ("", "")
        app = app_of(domain)
        cat = category(rel)
        batch.append((fid, ts, day, app, domain, rel, size, cat))
        a = per[app]
        a["files"] += 1
        a["bytes"] += size
        a["cats"][cat] += 1
        if ts:
            a["first"] = min(a["first"], ts) if a["first"] else ts
            a["last"] = max(a["last"], ts)
    ctx.con.executemany("insert or ignore into files values (?,?,?,?,?,?,?,?)", batch)
    for app, a in per.items():
        kind = "app" if not app.startswith("iOS system") else "system"
        ctx.con.execute("insert into domains values (?,?,?,?,?,?,?)",
                        (app, kind, a["files"], a["bytes"], a["first"], a["last"], json.dumps(a["cats"])))
    ctx.log(f"   indexed {len(batch):,} files in {len(per)} app/system domains")
    return len(batch)
