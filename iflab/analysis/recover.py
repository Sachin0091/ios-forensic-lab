"""Deleted-record recovery from SQLite databases.

When a row is deleted, SQLite usually leaves its bytes where they were:
  * freelist pages   - whole pages that were released (trunk + leaf pages)
  * freeblocks       - holes inside a b-tree page, chained from the page header
  * unallocated area - the gap between the cell-pointer array and the cell content
(unless the app enabled secure_delete, or the space was reused / vacuumed).

This module walks the file format directly (no SQLite library involved), carves those regions and pulls out
readable text, phone numbers, e-mail addresses and URLs. Results are leads, not proof: carved text can belong
to rows that still exist in an updated form. A matching -wal file, if present in the backup, is carved too.
"""
import re
import struct
from pathlib import Path

from .common import Ctx

MAX_DB = 60 * 1024 * 1024
MAX_STRINGS_PER_DB = 3000
TEXT_RE = re.compile(rb"(?:[\x20-\x7e]|[\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}|[\xf0-\xf4][\x80-\xbf]{3}){6,}")
URL_RE = re.compile(r"https?://\S+|www\.\S+")
MAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE_RE = re.compile(r"^\+?\d[\d ()-]{6,18}\d$")
NOISE_RE = re.compile(r"^(?:[A-Za-z0-9+/=]{24,}|[0-9A-F-]{32,}|[\W_]+|CREATE (?:TABLE|INDEX|TRIGGER|VIEW) .*)$")

KEY_DBS = [  # (domain, relative path, label)
    ("HomeDomain", "Library/SMS/sms.db", "Messages (sms.db)"),
    ("HomeDomain", "Library/CallHistoryDB/CallHistory.storedata", "Call history"),
    ("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb", "Contacts"),
    ("AppDomainGroup-group.com.apple.notes", "NoteStore.sqlite", "Notes"),
    ("HomeDomain", "Library/Safari/History.db", "Safari history"),
    ("HomeDomain", "Library/Calendar/Calendar.sqlitedb", "Calendar"),
    ("HomeDomain", "Library/Voicemail/voicemail.db", "Voicemail"),
]


def carve_regions(data: bytes) -> list[tuple[str, int, int, bytes]]:
    """Return (kind, page number, offset, bytes) for every region that may hold deleted data."""
    if len(data) < 512 or data[:16] != b"SQLite format 3\x00":
        return []
    ps = struct.unpack(">H", data[16:18])[0]
    ps = 65536 if ps == 1 else ps
    if ps < 512 or ps & (ps - 1):                 # page size must be a power of two, 512..65536
        return []
    reserved = data[20]
    usable = ps - reserved
    if usable < 480:
        return []
    npages = len(data) // ps
    out = []
    # freelist
    free = set()
    trunk, guard = struct.unpack(">I", data[32:36])[0], 0
    while 0 < trunk <= npages and guard < npages:
        guard += 1
        free.add(trunk)
        base = (trunk - 1) * ps
        nxt, cnt = struct.unpack(">II", data[base:base + 8])
        for i in range(min(cnt, (usable - 8) // 4)):
            leaf = struct.unpack(">I", data[base + 8 + 4 * i:base + 12 + 4 * i])[0]
            if 0 < leaf <= npages:
                free.add(leaf)
        trunk = nxt
    for pg in sorted(free):
        base = (pg - 1) * ps
        out.append(("free page", pg, base, data[base:base + usable]))
    # b-tree pages: freeblocks + unallocated space
    for pg in range(1, npages + 1):
        if pg in free:
            continue
        base = (pg - 1) * ps
        h = base + (100 if pg == 1 else 0)
        t = data[h]
        if t not in (0x02, 0x05, 0x0A, 0x0D):
            continue
        hdr = 12 if t in (0x02, 0x05) else 8
        fb, ncell, start = struct.unpack(">HHH", data[h + 1:h + 7])
        start = 65536 if start == 0 else start
        ua_from = h + hdr + 2 * ncell
        ua_to = base + min(start, usable)          # never run into the next page
        if ua_to - ua_from > 8:
            out.append(("unallocated", pg, ua_from - base, data[ua_from:ua_to]))
        seen = 0
        while fb and seen < 512:
            seen += 1
            o = base + fb
            if fb + 4 > usable:
                break
            nxt, size = struct.unpack(">HH", data[o:o + 4])
            if size > 4:
                out.append(("freeblock", pg, fb, data[o + 4:o + min(size, usable - fb)]))
            if nxt and nxt <= fb:
                break
            fb = nxt
    return out


def carve_wal(data: bytes) -> list[tuple[str, int, int, bytes]]:
    """Every frame of a -wal file: older versions of pages, often with since-deleted rows."""
    if len(data) < 32 or struct.unpack(">I", data[:4])[0] not in (0x377F0682, 0x377F0683):
        return []
    ps = struct.unpack(">I", data[8:12])[0]
    if ps < 512 or ps > 65536 or ps & (ps - 1):
        return []
    out, off = [], 32
    while off + 24 + ps <= len(data):
        pg = struct.unpack(">I", data[off:off + 4])[0]
        out.append(("wal frame", pg, off, data[off + 24:off + 24 + ps]))
        off += 24 + ps
    return out


def classify(s: str) -> str:
    if URL_RE.search(s):
        return "url"
    if MAIL_RE.search(s):
        return "email"
    if PHONE_RE.match(s.strip()):
        return "phone"
    return "text"


def strings(region: bytes) -> list[str]:
    out = []
    for m in TEXT_RE.finditer(region):
        s = m.group().decode("utf-8", "replace").strip()
        if len(s) >= 6 and not NOISE_RE.match(s) and sum(ch.isalnum() for ch in s) >= len(s) * 0.5:
            out.append(s)
    return out


def _map(path: Path):
    """Memory-map a file read-only (large databases / WAL files are not loaded into memory)."""
    import mmap
    f = open(path, "rb")
    try:
        return f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    except ValueError:                             # empty file
        return f, b""


def carve_db(path: Path, wal: Path | None = None) -> tuple[dict, list[tuple]]:
    files = []
    try:
        f, data = _map(path)
        files.append((f, data))
        regions = carve_regions(data)
        if wal and wal.exists():
            fw, wdata = _map(wal)
            files.append((fw, wdata))
            regions += carve_wal(wdata)
        seen, found = set(), []
        for kind, pg, off, blob in regions:
            if len(found) >= MAX_STRINGS_PER_DB:
                break
            for s in strings(blob):
                if s in seen:
                    continue
                seen.add(s)
                found.append((kind, pg, off, classify(s), s[:1000]))
                if len(found) >= MAX_STRINGS_PER_DB:
                    break
        stats = {"bytes": len(data), "free_pages": sum(1 for r in regions if r[0] == "free page"),
                 "carved_bytes": sum(len(r[3]) for r in regions), "regions": len(regions), "strings": len(found),
                 "nonzero": sum(len(r[3]) - r[3].count(0) for r in regions)}
        return stats, found
    finally:
        for f, m in files:
            if hasattr(m, "close"):
                m.close()
            f.close()


def run(ctx: Ctx):
    targets = []
    for dom, rel, label in KEY_DBS:
        p = ctx.path(dom, rel)
        if p:
            targets.append((label, dom, rel, p))
    # third-party app databases
    for fid, dom, rel, size in ctx.con.execute(
            """select file_id, domain, path, size from files where domain like 'AppDomain%'
               and (path like '%.sqlite' or path like '%.db' or path like '%.sqlitedb' or path like '%.storedata')
               and size between 8192 and ?""", (MAX_DB,)).fetchall():
        p = ctx.root / fid[:2] / fid
        if p.exists():
            targets.append((ctx.name(dom.split("-", 1)[-1]), dom, rel, p))
    n_db = n_str = carved = nonzero = 0
    for label, dom, rel, p in targets:
        try:
            wal = ctx.path(dom, rel + "-wal")
            stats, found = carve_db(p, wal)
        except Exception as e:
            ctx.log(f"   ! {rel}: {e}")
            continue
        if not stats["regions"]:
            continue
        n_db += 1
        n_str += len(found)
        carved += stats["carved_bytes"]
        nonzero += stats["nonzero"]
        ctx.con.execute("insert into recovered_dbs values (?,?,?,?,?,?,?,?)",
                        (label, dom, rel, stats["bytes"], stats["free_pages"], stats["carved_bytes"],
                         stats["strings"], int(bool(wal))))
        ctx.con.executemany("insert into recovered values (?,?,?,?,?,?,?)",
                            [(label, rel, kind, pg, off, cls, s) for kind, pg, off, cls, s in found])
    ctx.kv("recovery", "databases", n_db)
    ctx.kv("recovery", "strings", n_str)
    ctx.kv("recovery", "carved_bytes", carved)
    ctx.kv("recovery", "nonzero_bytes", nonzero)
    ctx.log(f"   deleted-data carving: {n_str:,} strings from {n_db} databases")
