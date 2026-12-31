"""Contacts + communication graph, Wi-Fi networks, Bluetooth devices, accounts, Notes, Calendar,
voicemail, and (if decrypted) the keychain."""
import gzip
import json
import plistlib
import re
import sqlite3
from collections import Counter, defaultdict

from .common import Ctx, open_ro


def _try(ctx: Ctx, label: str, fn):
    try:
        fn(ctx)
    except Exception as e:  # each artifact is optional
        ctx.log(f"   ! {label}: {e}")


def digits_key(v: str) -> str:
    d = re.sub(r"\D", "", v or "")
    return d[-9:] if len(d) >= 7 else ""


# ------------------------------------------------------------------ contacts
def contacts(ctx: Ctx):
    p = ctx.path("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb")
    if not p:
        return
    con = open_ro(p)
    labels = {}
    try:
        labels = {r[0]: re.sub(r"[_$!<>]", "", r[1] or "") for r in con.execute("select ROWID, value from ABMultiValueLabel")}
    except sqlite3.DatabaseError:
        pass
    vals = defaultdict(list)
    for rid, prop, label, value in con.execute("select record_id, property, label, value from ABMultiValue"):
        if value:
            kind = {3: "phone", 4: "email", 22: "url", 5: "address"}.get(prop)
            if kind in ("phone", "email", "url"):
                vals[rid].append((kind, labels.get(label, ""), str(value)))
    rows, points = [], []
    for rid, first, last, org, created, modified, note in con.execute(
            "select ROWID, First, Last, Organization, CreationDate, ModificationDate, Note from ABPerson"):
        name = " ".join(x for x in (first, last) if x) or org or next((v for k, _, v in vals[rid]), "") or f"#{rid}"
        ph = [v for k, _, v in vals[rid] if k == "phone"]
        em = [v for k, _, v in vals[rid] if k == "email"]
        rows.append((rid, name, org or "", ", ".join(ph), ", ".join(em), ctx.local(created, "apple")[0],
                     ctx.local(modified, "apple")[0], int(bool(note))))
        for k, lab, v in vals[rid]:
            points.append((rid, k, lab, v))
    ctx.con.executemany("insert into contacts values (?,?,?,?,?,?,?,?)", rows)
    ctx.con.executemany("insert into contact_points values (?,?,?,?)", points)
    ctx.log(f"   contacts: {len(rows)}")


def people(ctx: Ctx):
    """One row per person you communicated with, across calls, SMS/iMessage and app interactions."""
    con = ctx.con
    by_digits, by_email, by_name = {}, {}, {}
    for cid, kind, v in con.execute("select contact_id, kind, value from contact_points"):
        if kind == "phone" and digits_key(v):
            by_digits[digits_key(v)] = cid
        elif kind == "email":
            by_email[v.lower()] = cid
    names = {r[0]: r[1] for r in con.execute("select id, name from contacts")}
    for cid, n in names.items():
        by_name.setdefault(n.strip().lower(), cid)

    P = defaultdict(lambda: {"calls": 0, "call_min": 0.0, "sms_in": 0, "sms_out": 0, "app_in": 0, "app_out": 0,
                             "apps": Counter(), "first": "", "last": "", "ids": set()})

    def key(ident: str, name_hint: bool = False):
        ident = (ident or "").strip()
        if not ident:
            return None
        if name_hint:
            cid = by_name.get(ident.lower())
            return ("c", cid) if cid else ("n", ident)
        if "@" in ident:
            cid = by_email.get(ident.lower())
            return ("c", cid) if cid else ("h", ident.lower())
        d = digits_key(ident)
        if d:
            cid = by_digits.get(d)
            return ("c", cid) if cid else ("d", d)
        return ("h", ident)

    def touch(k, ts, ident):
        p = P[k]
        p["ids"].add(ident)
        if ts:
            p["first"] = min(p["first"], ts) if p["first"] else ts
            p["last"] = max(p["last"], ts)
        return p

    for ts, number, dur in con.execute("select ts, number, duration from calls"):
        k = key(number)
        if k:
            p = touch(k, ts, number)
            p["calls"] += 1
            p["call_min"] += (dur or 0) / 60
    for ts, handle, from_me in con.execute("select ts, handle, from_me from messages"):
        k = key(handle)
        if k:
            touch(k, ts, handle)["sms_out" if from_me else "sms_in"] += 1
    for ts, app, direction, target in con.execute("select ts, app, direction, target from interactions"):
        if app in ("com.apple.InCallService",):        # duplicates the call log
            continue
        k = key(target, name_hint=not re.search(r"\d{6,}|@", target or ""))
        if k:
            p = touch(k, ts, target)
            p["app_out" if direction == "outgoing" else "app_in"] += 1
            p["apps"][app] += 1
    rows = []
    for (kind, ident), p in P.items():
        total = p["calls"] + p["sms_in"] + p["sms_out"] + p["app_in"] + p["app_out"]
        name = names.get(ident) if kind == "c" else (ident if kind in ("n", "h") else next(iter(p["ids"])))
        rows.append((f"{kind}:{ident}", name, int(kind == "c"), ", ".join(sorted(p["ids"]))[:300], p["calls"],
                     round(p["call_min"], 1), p["sms_in"], p["sms_out"], p["app_in"], p["app_out"],
                     json.dumps(dict(p["apps"].most_common(6))), p["first"], p["last"], total))
    con.executemany("insert into people values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    ctx.log(f"   communication graph: {len(rows)} people / identifiers")


# ------------------------------------------------------------------ Wi-Fi
def wifi(ctx: Ctx):
    rows = []
    p = ctx.path("SystemPreferencesDomain", "com.apple.wifi.known-networks.plist")
    if p:
        for k, v in plistlib.loads(p.read_bytes()).items():
            ssid = v.get("SSID")
            ssid = ssid.decode(errors="replace") if isinstance(ssid, bytes) else (ssid or k.split(".", 3)[-1])
            bss = v.get("BSSList") or []
            last_bss = max((b.get("LastAssociatedAt") for b in bss if b.get("LastAssociatedAt")), default=None)
            rows.append((ssid, "known", ctx.local(v.get("AddedAt"))[0], ctx.local(v.get("JoinedByUserAt"))[0],
                         ctx.local(v.get("JoinedBySystemAt"))[0], ctx.local(v.get("LastDiscoveredAt"))[0],
                         ctx.local(last_bss)[0], ctx.local(v.get("UpdatedAt"))[0], int(bool(v.get("Hidden"))),
                         str(v.get("SupportedSecurityTypes") or ""), len(bss), str(v.get("AddReason") or ""),
                         int(bool(v.get("PersonalHotspot"))), int(bool(v.get("Public")))))
    p = ctx.path("HomeDomain", "Library/Preferences/com.apple.wifi.removed-networks.plist")
    if p:
        try:
            for k, v in plistlib.loads(p.read_bytes()).items():
                if isinstance(v, dict):
                    ssid = v.get("SSID")
                    ssid = ssid.decode(errors="replace") if isinstance(ssid, bytes) else (ssid or k)
                    rows.append((ssid, "removed", ctx.local(v.get("AddedAt"))[0], ctx.local(v.get("JoinedByUserAt"))[0],
                                 "", "", "", ctx.local(v.get("RemovedAt") or v.get("UpdatedAt"))[0], 0, "", 0,
                                 str(v.get("AddReason") or ""), 0, 0))
        except Exception:
            pass
    ctx.con.executemany("insert into wifi values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    ctx.log(f"   Wi-Fi networks: {len(rows)}")


# ------------------------------------------------------------------ Bluetooth
def bluetooth(ctx: Ctx):
    rows = []
    for dom, rel, p in ctx.find("%com.apple.MobileBluetooth.ledevices.%.db"):
        kind = "paired (BLE)" if "paired" in rel else "seen nearby (BLE)"
        con = open_ro(p)
        for (t,) in con.execute("select name from sqlite_master where type='table'"):
            cols = {r[1] for r in con.execute(f"pragma table_info('{t}')")}
            if "Name" not in cols:
                continue
            sel = ", ".join(c if c in cols else "NULL" for c in ("Name", "Address", "LastSeenTime", "LastConnectionTime"))
            for name, addr, seen, conn in con.execute(f"select {sel} from '{t}'"):
                rows.append((name or "", addr or "", kind, ctx.local(seen)[0], ctx.local(conn)[0]))
    p = ctx.path("SysSharedContainerDomain-systemgroup.com.apple.bluetooth",
                 "Library/Preferences/com.apple.MobileBluetooth.devices.plist")
    if p:
        for addr, v in plistlib.loads(p.read_bytes()).items():
            if isinstance(v, dict):
                rows.append((v.get("Name") or v.get("DefaultName") or "", addr, "paired (classic)",
                             ctx.local(v.get("LastSeenTime"))[0], ""))
    ctx.con.executemany("insert into bluetooth values (?,?,?,?,?)", rows)
    ctx.log(f"   Bluetooth devices: {len(rows)}")


# ------------------------------------------------------------------ accounts
def accounts(ctx: Ctx):
    p = ctx.path("HomeDomain", "Library/Accounts/Accounts3.sqlite")
    if not p:
        return
    con = open_ro(p)
    rows = con.execute("""select t.ZACCOUNTTYPEDESCRIPTION, a.ZUSERNAME, a.ZACCOUNTDESCRIPTION, a.ZDATE,
                                 a.ZOWNINGBUNDLEID, a.ZACTIVE, t.ZIDENTIFIER
                          from ZACCOUNT a left join ZACCOUNTTYPE t on t.Z_PK = a.ZACCOUNTTYPE""").fetchall()
    ctx.con.executemany("insert into accounts values (?,?,?,?,?,?,?)",
                        [(t or tid or "", u or "", d or "", ctx.local(dt, "apple")[0], ctx.name(b) if b else "",
                          int(bool(act)), tid or "") for t, u, d, dt, b, act, tid in rows])
    ctx.log(f"   accounts: {len(rows)}")


# ------------------------------------------------------------------ Notes
def _pb_fields(b: bytes):
    """Minimal protobuf walker: yields (field number, wire type, value)."""
    i = 0
    while i < len(b):
        k, i = _varint(b, i)
        f, wt = k >> 3, k & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 2:
            n, i = _varint(b, i)
            v, i = b[i:i + n], i + n
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            return
        yield f, wt, v


def _varint(b, i):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if not c & 0x80:
            return r, i


def note_text(blob: bytes) -> str:
    """NoteStore ZDATA = gzip(protobuf): Document.2 -> Note.3 -> note_text.2"""
    try:
        data = gzip.decompress(blob)
        for f, wt, v in _pb_fields(data):
            if f == 2 and wt == 2:
                for f2, wt2, v2 in _pb_fields(v):
                    if f2 == 3 and wt2 == 2:
                        for f3, wt3, v3 in _pb_fields(v2):
                            if f3 == 2 and wt3 == 2:
                                return v3.decode("utf-8", "replace").replace("￼", "[attachment]")
    except Exception:
        pass
    return ""


def notes(ctx: Ctx):
    p = ctx.path("AppDomainGroup-group.com.apple.notes", "NoteStore.sqlite")
    if not p:
        return
    con = open_ro(p)
    cols = [r[1] for r in con.execute("pragma table_info(ZICCLOUDSYNCINGOBJECT)")]

    def co(prefix):
        cs = [f"o.{c}" for c in cols if re.fullmatch(prefix + r"\d*", c)]
        return f"coalesce({', '.join(cs)})" if len(cs) > 1 else (cs[0] if cs else "NULL")

    fcols = [f"f.{c}" for c in cols if re.fullmatch(r"ZTITLE\d*", c)]
    ftitle = f"coalesce({', '.join(fcols)})" if len(fcols) > 1 else (fcols[0] if fcols else "NULL")
    q = f"""select o.Z_PK, {co('ZTITLE')}, {co('ZSNIPPET')}, {co('ZCREATIONDATE')}, {co('ZMODIFICATIONDATE')},
                   {ftitle}, {co('ZISPASSWORDPROTECTED')}, {co('ZMARKEDFORDELETION')}, d.ZDATA
            from ZICCLOUDSYNCINGOBJECT o join ZICNOTEDATA d on d.ZNOTE = o.Z_PK
            left join ZICCLOUDSYNCINGOBJECT f on f.Z_PK = o.ZFOLDER"""
    rows = []
    for pk, title, snip, cr, mo, folder, locked, deleted, data in con.execute(q):
        body = "" if locked else note_text(data or b"")
        ts, day = ctx.local(cr, "apple")
        rows.append((pk, title or "", folder or "", ts, day, ctx.local(mo, "apple")[0], int(bool(locked)),
                     int(bool(deleted)) or int((folder or "").lower() == "recently deleted"), body or snip or ""))
    ctx.con.executemany("insert into notes values (?,?,?,?,?,?,?,?,?)", rows)
    ctx.log(f"   notes: {len(rows)}")


# ------------------------------------------------------------------ calendar
def calendar(ctx: Ctx):
    p = ctx.path("HomeDomain", "Library/Calendar/Calendar.sqlitedb")
    if not p:
        return
    con = open_ro(p)
    rows = []
    for summ, s, e, allday, cal, loc, created in con.execute(
            """select i.summary, i.start_date, i.end_date, i.all_day, c.title, l.title, i.creation_date
               from CalendarItem i left join Calendar c on c.ROWID = i.calendar_id
               left join Location l on l.ROWID = i.location_id where i.entity_type != 3 or i.entity_type is null"""):
        ts, day = ctx.local(s, "apple")
        rows.append((ts, day, ctx.local(e, "apple")[0], summ or "", cal or "", loc or "", int(bool(allday)),
                     ctx.local(created, "apple")[0]))
    ctx.con.executemany("insert into calendar values (?,?,?,?,?,?,?,?)", rows)
    ctx.log(f"   calendar events: {len(rows)}")


def voicemail(ctx: Ctx):
    p = ctx.path("HomeDomain", "Library/Voicemail/voicemail.db")
    if not p:
        return
    con = open_ro(p)
    def when(v):   # voicemail.db mixes Unix time (date) and Apple-epoch time (trashed_date)
        if v and isinstance(v, (int, float)) and 0 < v < 9.5e8:
            return ctx.local(v, "apple")[0]
        return ctx.local(v)[0]
    rows = [(*ctx.local(d), s or "", cb or "", dur, when(t))
            for d, s, cb, dur, t in con.execute("select date, sender, callback_num, duration, trashed_date from voicemail")]
    ctx.con.executemany("insert into voicemail values (?,?,?,?,?,?)", rows)


def keychain_import(ctx: Ctx):
    p = ctx.case.path / "keychain.db"
    if not p.exists():
        return
    ctx.con.execute("attach database ? as kc", (str(p),))
    try:
        ctx.con.execute("insert into keychain select * from kc.keychain")
        for k, v in ctx.con.execute("select key, value from kc.keychain_info").fetchall():
            ctx.kv("keychain", k, v)
        ctx.con.commit()
    finally:
        ctx.con.execute("detach database kc")


def run(ctx: Ctx):
    for label, fn in (("contacts", contacts), ("people graph", people), ("Wi-Fi", wifi),
                      ("Bluetooth", bluetooth), ("accounts", accounts), ("notes", notes),
                      ("calendar", calendar), ("voicemail", voicemail), ("keychain", keychain_import)):
        _try(ctx, label, fn)
