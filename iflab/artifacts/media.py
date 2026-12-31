"""Photos library, music and media files found in apps."""
import re

from . import decode
from .engine import artifact, sql

CAT = "Photos & media"
PH = "CameraRollDomain/Media/PhotoData/Photos.sqlite"
SYN = "HomeDomain/Library/Photos/Libraries/Syndication.photoslibrary/database/Photos.sqlite"
SAVED = {0: "", 1: "Back camera", 2: "Front camera", 3: "Another app", 6: "Another app", 8: "Another app", 9: "Saved from an app", 12: "SharePlay / AirDrop"}


@artifact("photos_all", CAT, "Photos and videos", "Every item in the Photos library with its history: where it came from, views, shares, edits, location and trash state.",
          [("Taken", "t:apple"), ("Added", "t:apple"), "File", "Original name", "Kind", "Came from", "Camera", "Lens", "Latitude", "Longitude", "People",
           "Albums", "Views", "Plays", "Shares", ("Last viewed", "t:apple"), ("Last shared", "t:apple"), ("Changed", "t:apple"), ("Favorite", "yes"),
           ("Hidden", "yes"), ("Edited", "yes"), ("Deleted", "t:apple"), "Seconds", "Size", "Bytes", "Time zone", "Caption", "Folder", "UUID"])
def photos(src):
    for f in src.files(PH, SYN):
        t = src.tables(f)
        link = next((x for x in t if re.fullmatch(r"Z_\d+ASSETS", x) and _has(src, f, x, "ALBUMS")), None)
        albums = {}
        if link:
            n = link[2:-6]
            cols = [r[1] for r in src.query(f, f"select * from pragma_table_info('{link}')")]
            ca = next((c for c in cols if re.fullmatch(r"Z_\d+ALBUMS", c)), f"Z_{n}ALBUMS")
            cs = next((c for c in cols if re.fullmatch(r"Z_\d+ASSETS", c)), "Z_3ASSETS")
            for a, name in src.query(f, f"""select j.{cs}, g.ZTITLE from {link} j join ZGENERICALBUM g on g.Z_PK = j.{ca} where g.ZTITLE is not null"""):
                albums.setdefault(a, []).append(name)
        faces = {}
        for col in ("ZASSETFORFACE", "ZASSET"):
            for a, name in src.query(f, f"""select distinct d.{col}, coalesce(nullif(p.ZFULLNAME, ''), p.ZDISPLAYNAME) from ZDETECTEDFACE d
                    join ZPERSON p on p.Z_PK = {'d.ZPERSONFORFACE' if col == 'ZASSETFORFACE' else 'd.ZPERSON'} where coalesce(p.ZFULLNAME, p.ZDISPLAYNAME, '') != ''"""):
                if a:
                    faces.setdefault(a, []).append(name)
        for r in src.query(f, """select a.Z_PK, a.ZDATECREATED, a.ZADDEDDATE, a.ZFILENAME, x.ZORIGINALFILENAME, a.ZKIND, a.ZKINDSUBTYPE, a.ZISDETECTEDSCREENSHOT,
                x.ZIMPORTEDBYBUNDLEIDENTIFIER, x.ZIMPORTEDBYDISPLAYNAME, x.ZIMPORTEDBY, e.ZCAMERAMAKE, e.ZCAMERAMODEL, e.ZLENSMODEL, a.ZLATITUDE, a.ZLONGITUDE,
                x.ZVIEWCOUNT, x.ZPLAYCOUNT, x.ZSHARECOUNT, x.ZLASTVIEWEDDATE, a.ZLASTSHAREDDATE, a.ZMODIFICATIONDATE, a.ZFAVORITE, a.ZHIDDEN, a.ZADJUSTMENTSSTATE,
                case when a.ZTRASHEDSTATE > 0 then coalesce(a.ZTRASHEDDATE, 1) end, a.ZDURATION, a.ZWIDTH, a.ZHEIGHT, x.ZORIGINALFILESIZE, x.ZTIMEZONENAME,
                s.ZLONGDESCRIPTION, a.ZDIRECTORY, a.ZUUID from ZASSET a left join ZADDITIONALASSETATTRIBUTES x on x.ZASSET = a.Z_PK
                left join ZEXTENDEDATTRIBUTES e on e.ZASSET = a.Z_PK left join ZASSETDESCRIPTION s on s.ZASSETATTRIBUTES = x.Z_PK order by a.ZDATECREATED desc"""):
            kind = "Video" if r[5] == 1 else "Screenshot" if r[7] else "Screen recording" if r[6] == 103 else {2: "Live Photo", 10: "Screenshot"}.get(r[6], "Photo")
            lat, lon = (r[14], r[15]) if r[14] is not None and -90 <= r[14] <= 90 and (r[14] or r[15]) and r[15] != -180 else (None, None)
            yield (r[1], r[2], r[3], r[4], kind, src.app(r[8]) if r[8] else r[9] or SAVED.get(r[10], ""),
                   " ".join(x for x in (r[11], r[12]) if x), r[13], lat, lon, ", ".join(faces.get(r[0], [])), ", ".join(albums.get(r[0], [])),
                   r[16], r[17], r[18], r[19], r[20], r[21], r[22], r[23], bool(r[24]), r[25], round(r[26] or 0, 1) or None,
                   f"{r[27]} x {r[28]}", r[29], r[30], r[31], r[32], r[33])


def _has(src, f, table, part):
    return any(part in r[1] for r in src.query(f, f"select * from pragma_table_info('{table}')"))


sql("photo_camera", CAT, "Camera settings", "Exposure and lens data of photos and videos.", PH,
    """select a.ZDATECREATED, a.ZFILENAME, e.ZCAMERAMAKE, e.ZCAMERAMODEL, e.ZLENSMODEL, e.ZISO, round(e.ZAPERTURE, 2), e.ZSHUTTERSPEED, round(e.ZFOCALLENGTH, 1),
       e.ZFOCALLENGTHIN35MM, case e.ZFLASHFIRED when 1 then 'yes' else '' end, e.ZCODEC, round(e.ZFPS, 1), e.ZGENERATIVEAITYPE, e.ZCREDIT
       from ZEXTENDEDATTRIBUTES e join ZASSET a on a.Z_PK = e.ZASSET order by 1 desc""",
    [("Taken", "t:apple"), "File", "Make", "Model", "Lens", "ISO", "Aperture", "Shutter (s)", "Focal length (mm)", "35 mm equivalent", "Flash", "Codec", "Frames/s",
     "AI type", "Credit"], search=False)
sql("photo_albums", CAT, "Albums", "Albums and folders, including deleted ones.", PH,
    """select g.ZCREATIONDATE, g.ZTITLE, case g.ZKIND when 2 then 'Album' when 1505 then 'Shared album' when 4000 then 'Folder' when 1507 then 'Smart album'
       when 3999 then 'Root' else 'Type ' || g.ZKIND end, g.ZCACHEDCOUNT, g.ZSTARTDATE, g.ZENDDATE, g.ZTRASHEDSTATE, g.ZCLOUDOWNERFULLNAME, g.ZIMPORTEDBYBUNDLEIDENTIFIER
       from ZGENERICALBUM g where g.ZTITLE is not null order by 1 desc""",
    [("Created", "t:apple"), "Album", "Kind", "Items", ("First item", "t:apple"), ("Last item", "t:apple"), ("Deleted", "yes"), "Shared by", "Made by app"])
sql("photo_people", CAT, "People in photos", "Faces grouped by person, with names you gave them.", PH,
    """select coalesce(nullif(p.ZFULLNAME, ''), p.ZDISPLAYNAME, 'Unnamed person'), p.ZFACECOUNT, min(a.ZDATECREATED), max(a.ZDATECREATED), count(distinct a.Z_PK), p.ZPERSONURI
       from ZPERSON p left join ZDETECTEDFACE d on d.ZPERSONFORFACE = p.Z_PK left join ZASSET a on a.Z_PK = d.ZASSETFORFACE
       group by p.Z_PK having count(a.Z_PK) > 0 order by 5 desc""",
    ["Person", "Faces", ("First photo", "t:apple"), ("Last photo", "t:apple"), "Photos", "Contact link"])
sql("photo_faces", CAT, "Faces found", "Every face detected in the library.", PH,
    """select a.ZDATECREATED, a.ZFILENAME, coalesce(nullif(p.ZFULLNAME, ''), p.ZDISPLAYNAME, ''), round(d.ZCENTERX, 3), round(d.ZCENTERY, 3), round(d.ZSIZE, 3),
       d.ZQUALITYMEASURE, d.ZHIDDEN from ZDETECTEDFACE d join ZASSET a on a.Z_PK = coalesce(d.ZASSETFORFACE, d.ZASSETFORTORSO) left join ZPERSON p on p.Z_PK = d.ZPERSONFORFACE order by 1 desc""",
    [("Taken", "t:apple"), "File", "Person", "X", "Y", "Size", "Quality", ("Hidden", "yes")], search=False)
sql("photo_moments", "Location", "Photo places", "Groups of photos by time and place, with the place names Photos worked out.", PH,
    """select ZSTARTDATE, ZENDDATE, ZTITLE, ZSUBTITLE, ZAPPROXIMATELATITUDE, ZAPPROXIMATELONGITUDE, ZCACHEDCOUNT from ZMOMENT
       where ZAPPROXIMATELATITUDE between -90 and 90 and ZAPPROXIMATELATITUDE != 0 order by 1 desc""",
    [("From", "t:apple"), ("To", "t:apple"), "Place", "Details", "Latitude", "Longitude", "Photos"])
sql("photo_edits", CAT, "Edited photos", "Photos changed after they were taken, and the editor used.", PH,
    """select u.ZADJUSTMENTTIMESTAMP, a.ZFILENAME, a.ZDATECREATED, u.ZEDITORLOCALIZEDNAME, u.ZADJUSTMENTFORMATIDENTIFIER from ZUNMANAGEDADJUSTMENT u
       join ZADDITIONALASSETATTRIBUTES x on x.Z_PK = u.ZASSETATTRIBUTES join ZASSET a on a.Z_PK = x.ZASSET order by 1 desc""",
    [("Edited", "t:apple"), "File", ("Taken", "t:apple"), "Editor", "Format"], timeline="Photo edited")
sql("photo_changes", CAT, "Photo library changes", "Library transactions: what iOS inserted, updated and deleted, and the process that did it.", PH,
    """select t.ZTIMESTAMP, c.ZNAME, b.ZNAME, sum(h.ZCHANGETYPE = 0), sum(h.ZCHANGETYPE = 1), sum(h.ZCHANGETYPE = 2),
       (select count(*) from ACHANGE d join Z_PRIMARYKEY k on k.Z_ENT = d.ZENTITY where d.ZTRANSACTIONID = t.Z_PK and d.ZCHANGETYPE = 2 and k.Z_NAME = 'Asset')
       from ATRANSACTION t left join ACHANGE h on h.ZTRANSACTIONID = t.Z_PK left join ATRANSACTIONSTRING c on c.Z_PK = t.ZCONTEXTNAMETS
       left join ATRANSACTIONSTRING b on b.Z_PK = t.ZBUNDLEIDTS group by t.Z_PK order by 1 desc""",
    [("Time", "t:apple"), "Part of Photos", "Process", "Inserted", "Updated", "Deleted", "Photos deleted"], search=False)
sql("photo_deletions", CAT, "Permanently deleted photos", "Items removed from the library for good. The library keeps the deletion record, and sometimes the identifier.", PH,
    """select t.ZTIMESTAMP, d.ZENTITYPK, coalesce(d.ZTOMBSTONE0, d.ZTOMBSTONE1, d.ZTOMBSTONE2), c.ZNAME from ACHANGE d join Z_PRIMARYKEY k on k.Z_ENT = d.ZENTITY
       join ATRANSACTION t on t.Z_PK = d.ZTRANSACTIONID left join ATRANSACTIONSTRING c on c.Z_PK = t.ZCONTEXTNAMETS
       where d.ZCHANGETYPE = 2 and k.Z_NAME = 'Asset' order by 1 desc""",
    [("Deleted", "t:apple"), "Library row", "Identifier", "Part of Photos"], timeline="Photo permanently deleted")
sql("photo_migrations", "Device & system", "iOS updates seen by Photos", "Library upgrades, which date iOS updates and moves to a new phone.", PH,
    "select ZMIGRATIONDATE, ZOSVERSION, ZHARDWAREMODEL, ZSOURCEMODELVERSION, ZMODELVERSION, ZDEVICEUNIQUEID from ZMIGRATIONHISTORY order by 1 desc",
    [("Time", "t:apple"), "iOS build", "Phone", "From version", "To version", "Device id"], timeline="iOS update")


@artifact("media_files", "Files", "Media in apps", "Images, videos, audio and documents stored by apps, outside the Photos library. Found by content, so renamed files are included.",
          [("Changed", "t:unix"), "App", "File", "Type", "Bytes", "SHA-256", "Folder"], search=True)
def media_files(src):
    for f in src.all:
        if f.domain == "CameraRollDomain":
            continue
        d = src.digests.get(f.fid)
        kind = d[2] if d else decode.magic(f.local, f.path)
        if kind.rsplit(" ", 1)[-1] in decode.MEDIA:
            src.use(f)
            head, _, name = f.path.rpartition("/")
            yield f.mtime, src.app(f.app), name, kind, f.size, d[0] if d else "", head


@artifact("ai_images", CAT, "AI and content credentials", "Images carrying C2PA content credentials, which state how they were made. An AI label here was written by the tool that made the image.",
          [("Changed", "t:unix"), "File", "App", "AI use declared", "Origin as written in the file", "Tool"], timeline="")
def ai_images(src):
    for f in src.all:
        d = src.digests.get(f.fid)
        kind = d[2] if d else decode.magic(f.local, f.path)
        if not kind.endswith("image") or f.size > 80_000_000 or "/Thumbnails/" in f.path or (d and not d[3]):
            continue
        data = f.local.read_bytes()
        if b"c2pa" not in data and b"digitalSourceType" not in data and b"DigitalSourceType" not in data:
            continue
        types = {m.decode() for m in re.findall(rb"digitalsourcetype/([A-Za-z]{4,60})", data)}
        if not types and b"c2pa" not in data:
            continue
        tool = re.search(rb"(?:softwareAgent|claim_generator|claim_generator_info)[^A-Za-z]{1,12}(?:dname[^A-Za-z]{1,3})?([\x20-\x7e]{3,60})", data)
        src.use(f)
        ai = "Edited with AI" if any(t.startswith("compositeWithTrained") for t in types) else \
            "Made by AI" if any(t.startswith("trainedAlgorithmic") for t in types) else "Not stated"
        yield f.mtime, f.path.rsplit("/", 1)[-1], src.app(f.app), ai, ", ".join(sorted(types)), tool[1].decode() if tool else ""


@artifact("music_events", CAT, "Apple Music playback", "Playback events recorded by the Music app.", [("Time", "t:auto"), "App", "Event", "Title", "Details"], timeline="Music")
def music(src):
    for f in src.files("*/*PlaybackEventStreams*/Database"):
        for t, t2, _, kind, payload in src.query(f, "select _ns, monoTimebaseNS + monoAbsolute, userNS, type, payload from events order by 1 desc"):
            p = payload if isinstance(payload, bytes) else str(payload or "").encode()
            d = decode.plist(p)
            if d is None:
                try:
                    import json
                    d = json.loads(p)
                except ValueError:
                    d = {}
            flat = dict(decode.flatten(decode.simplify(d)))
            title = next((v for k, v in flat.items() if k.rsplit(" > ", 1)[-1].lower() in ("title", "item-title", "track-title") and v), "")
            yield t or t2, src.app(f.app), kind, title, decode.dumps(d)


@artifact("music_searches", CAT, "Music searches", "Items found through search in the Music app.", [("Time", "t:auto"), "Title", "Kind", "Details"], timeline="Music search")
def music_searches(src):
    for f in src.files("HomeDomain/Library/Preferences/com.apple.Music.plist", "*/Library/Preferences/com.apple.Music.plist"):
        for k, v in (src.plist(f) or {}).items():
            if "recent" in k.lower() and "search" in k.lower():
                v = decode.plist(v) if isinstance(v, bytes) else v
                for x in v if isinstance(v, list) else [v]:
                    s = decode.simplify(x)
                    flat = dict(decode.flatten(s)) if isinstance(s, dict) else {}
                    yield next((y for y in flat.values() if isinstance(y, str) and y.endswith(" UTC")), None), \
                        next((y for n, y in flat.items() if n.rsplit(" > ", 1)[-1].lower() in ("title", "name", "itemtitle")), ""), k, decode.dumps(x)


sql("books", CAT, "Books", "Books and PDFs in the Books app.", "*/BKLibrary/BKLibrary*.sqlite",
    "select ZLASTOPENDATE, ZCREATIONDATE, ZTITLE, ZAUTHOR, round(ZREADINGPROGRESS * 100), ZPATH from ZBKLIBRARYASSET order by 1 desc",
    [("Last opened", "t:apple"), ("Added", "t:apple"), "Title", "Author", "Read (%)", "File"])
