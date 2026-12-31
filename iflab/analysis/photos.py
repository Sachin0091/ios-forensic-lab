"""Photos library (Photos.sqlite): every photo / video with time, GPS, source app, trash state,
plus the backup file ids of its JPG thumbnail and original so the GUI can show a gallery."""
import hashlib

from .common import Ctx, open_ro

DOMAIN = "CameraRollDomain"


def _fid(rel: str) -> str:
    return hashlib.sha1(f"{DOMAIN}-{rel}".encode()).hexdigest()


def run(ctx: Ctx):
    p = ctx.path(DOMAIN, "Media/PhotoData/Photos.sqlite")
    if not p:
        ctx.log("   no Photos library in this backup")
        return
    con = open_ro(p)
    table = "ZASSET" if con.execute("select 1 from sqlite_master where name='ZASSET'").fetchone() else "ZGENERICASSET"   # iOS 13 and earlier
    cols = {r[1] for r in con.execute(f"pragma table_info({table})")}
    acols = {r[1] for r in con.execute("pragma table_info(ZADDITIONALASSETATTRIBUTES)")}

    def c(name, table_cols=cols, prefix="a."):
        return f"{prefix}{name}" if name in table_cols else "NULL"

    q = f"""select a.Z_PK, {c('ZDATECREATED')}, {c('ZADDEDDATE')}, {c('ZMODIFICATIONDATE')}, {c('ZKIND')},
                   {c('ZDIRECTORY')}, {c('ZFILENAME')}, {c('ZUNIFORMTYPEIDENTIFIER')}, {c('ZLATITUDE')},
                   {c('ZLONGITUDE')}, {c('ZTRASHEDSTATE')}, {c('ZTRASHEDDATE')}, {c('ZHIDDEN')}, {c('ZFAVORITE')},
                   {c('ZISDETECTEDSCREENSHOT')}, {c('ZWIDTH')}, {c('ZHEIGHT')}, {c('ZDURATION')},
                   {c('ZORIGINALFILENAME', acols, 'x.')}, {c('ZIMPORTEDBYBUNDLEIDENTIFIER', acols, 'x.')},
                   {c('ZIMPORTEDBYDISPLAYNAME', acols, 'x.')}, {c('ZORIGINALFILESIZE', acols, 'x.')},
                   {c('ZVIEWCOUNT', acols, 'x.')}, {c('ZSHARECOUNT', acols, 'x.')}, {c('ZUUID')}
            from {table} a left join ZADDITIONALASSETATTRIBUTES x on x.ZASSET = a.Z_PK"""
    rows, n_gps, n_trash = [], 0, 0
    for (pk, created, added, modified, kind, d, fn, uti, lat, lon, trashed, trashed_at, hidden, fav, shot,
         w, h, dur, orig, imp_bundle, imp_name, size, views, shares, uuid) in con.execute(q):
        ts, day = ctx.local(created, "apple")
        if lat is None or lon is None or not (-90 <= lat <= 90) or lat == 0 or lon in (0, -180):
            lat = lon = None
        else:
            n_gps += 1
        if trashed:
            n_trash += 1
        rel = f"Media/{d}/{fn}" if d and fn else ""
        thumb = f"Media/PhotoData/Thumbnails/V2/{d}/{fn}/5005.JPG" if d and fn else ""
        fid = _fid(rel) if rel and ctx.path(DOMAIN, rel) else ""
        tid = _fid(thumb) if thumb and ctx.path(DOMAIN, thumb) else ""
        media = "video" if kind == 1 else ("screenshot" if shot else "photo")
        source = ctx.name(imp_bundle) if imp_bundle else (imp_name or ("Camera" if d and d.startswith("DCIM") else ""))
        rows.append((pk, ts, day, ctx.local(added, "apple")[0], ctx.local(modified, "apple")[0], media, fn or "",
                     orig or "", uti or "", d or "", lat, lon, int(bool(trashed)), ctx.local(trashed_at, "apple")[0],
                     int(bool(hidden)), int(bool(fav)), w, h, round(dur or 0, 1), source, size, views, shares,
                     fid, tid, uuid or ""))
    ctx.con.executemany(f"insert into photos values ({','.join('?' * 26)})", rows)
    ctx.kv("photos", "total", len(rows))
    ctx.kv("photos", "with_gps", n_gps)
    ctx.kv("photos", "recently_deleted", n_trash)
    ctx.log(f"   photos: {len(rows):,} items, {n_gps:,} with GPS, {n_trash} in Recently Deleted")
