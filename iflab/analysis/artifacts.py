"""Apps, calls, messages, interactions, data usage, permissions, location, web history,
spyware alerts. Most of it is read from mvt's JSON output; SMS/iMessage comes straight
from sms.db so conversations can be grouped by chat."""
import csv
import json
from collections import defaultdict

from .common import Ctx, open_ro

TCC = {"kTCCServiceCamera": "Camera", "kTCCServiceMicrophone": "Microphone", "kTCCServicePhotos": "Photos",
       "kTCCServicePhotosAdd": "Photos (add only)", "kTCCServiceAddressBook": "Contacts",
       "kTCCServiceMotion": "Motion & Fitness", "kTCCServiceBluetoothAlways": "Bluetooth",
       "kTCCServiceCalendar": "Calendar", "kTCCServiceMediaLibrary": "Media library",
       "kTCCServiceSpeechRecognition": "Speech recognition", "kTCCServiceUserTracking": "Tracking",
       "kTCCServiceFaceID": "Face ID", "kTCCServiceReminders": "Reminders",
       "kTCCServiceWillow": "Home", "kTCCServiceFocusStatus": "Focus status",
       "kTCCServiceNearbyInteraction": "Nearby interaction", "kTCCServiceExposureNotification": "Exposure"}
ALLOWED = {"2", "3", "allowed", "limited"}


def apps(ctx: Ctx):
    first = {r[0]: r[1:] for r in ctx.con.execute("select app, first, last, files, bytes from domains")}
    for a in ctx.mvt_json("applications"):
        b = a.get("softwareVersionBundleId") or a.get("name")
        if not b:
            continue
        ctx.names[b] = a.get("itemName") or a.get("title") or b
        f, l, n, size = first.get(b, ("", "", 0, 0))
        store = "App Store"
        if a.get("sideLoadedDeviceBasedVPP") or not a.get("itemId"):
            store = "Not from App Store (sideloaded / enterprise / TestFlight?)"
        if a.get("isFactoryInstall"):
            store = "Factory install"
        ctx.con.execute("insert or replace into apps values (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (b, ctx.names[b], a.get("bundleShortVersionString"), a.get("artistName"),
                         a.get("genre"), (a.get("isodate") or "")[:10], f, l, n, size, "", store))
    if not ctx.names:                                   # file system images have no Info.plist: use the app containers
        for b, f, l, n, size in ctx.con.execute("select app, first, last, files, bytes from domains where kind = 'app' and app like '%.%'").fetchall():
            if not b.startswith("group.") and not b.startswith("com.apple."):
                ctx.con.execute("insert or replace into apps values (?,?,?,?,?,?,?,?,?,?,?,?)", (b, b, "", "", "", "", f, l, n, size, "", "App container"))
    ctx.log(f"   {len(ctx.names)} installed apps")


def device_info(ctx: Ctx):
    bi = ctx.mvt.joinpath("backup_info.json")
    if bi.exists():
        try:
            for k, v in json.loads(bi.read_text()).items():
                if k != "Installed Applications":
                    ctx.kv("device", k, v)
        except ValueError:
            pass
    dj = ctx.case.path / "device_info.json"
    if dj.exists():
        for k, v in json.loads(dj.read_text()).items():
            ctx.kv("device_live", k, v)
    for k in ("contacts", "calendar", "shortcuts", "safari_browser_state", "urls"):
        ctx.kv("counts", k, len(ctx.mvt_json(k)))


def calls(ctx: Ctx):
    rows = []
    for c in ctx.mvt_json("calls"):
        ts, day = ctx.local(c.get("isodate"))
        rows.append((ts, day, c.get("number"), float(c.get("duration") or 0), c.get("provider"), c.get("location")))
    ctx.con.executemany("insert into calls values (?,?,?,?,?,?)", rows)
    ctx.log(f"   {len(rows)} calls")


def _attributed_text(blob) -> str:
    """Extract the plain string from an NSAttributedString 'streamtyped' blob."""
    if not blob:
        return ""
    try:
        b = bytes(blob)
        i = b.find(b"NSString")
        if i < 0:
            return ""
        b = b[i + 8:]
        j = b.find(b"\x2b")
        b = b[j + 1:]
        n, start = b[0], 1
        if n == 0x81:
            n, start = int.from_bytes(b[1:3], "little"), 3
        elif n == 0x82:
            n, start = int.from_bytes(b[1:4], "little"), 4
        return b[start:start + n].decode("utf-8", "replace")
    except Exception:
        return ""


def messages(ctx: Ctx):
    p = ctx.path("HomeDomain", "Library/SMS/sms.db")
    if not p:
        ctx.log("   sms.db not in backup")
        return
    con = open_ro(p)
    q = """select m.ROWID, m.date, m.text, m.attributedBody, m.is_from_me, m.service, h.id,
                  coalesce(nullif(c.display_name,''), c.chat_identifier, h.id), m.cache_has_attachments
           from message m left join handle h on h.ROWID = m.handle_id
           left join chat_message_join cmj on cmj.message_id = m.ROWID
           left join chat c on c.ROWID = cmj.chat_id"""
    rows = []
    for rid, date, text, ab, me, svc, handle, chat, att in con.execute(q):
        d = float(date or 0)
        if d > 1e12:
            d /= 1e9
        ts, day = ctx.local(d, "apple")
        rows.append((rid, ts, day, chat or handle or "?", handle, svc, me, text or _attributed_text(ab), att))
    ctx.con.executemany("insert into messages values (?,?,?,?,?,?,?,?,?)", rows)
    ctx.log(f"   {len(rows)} SMS/iMessage messages")


def interactions(ctx: Ctx):
    rows = []
    for r in ctx.mvt_json("interaction_c"):
        ts, day = ctx.local(r.get("start_date") or r.get("isodate"))
        if not ts:
            continue
        target = r.get("recipient_display_name") or r.get("sender_display_name") or r.get("group_name") or ""
        rows.append((ts, day, ctx.name(r.get("bundle_id")), (r.get("direction") or "").lower(), target))
    ctx.con.executemany("insert into interactions values (?,?,?,?,?)", rows)
    ctx.log(f"   {len(rows)} app interactions (calls/messages/mail sent or received)")


def datausage(ctx: Ctx):
    agg = defaultdict(lambda: [0.0, 0.0, "", ""])
    for r in ctx.mvt_json("datausage"):
        k = ctx.name(r.get("bundle_id") or r.get("proc_name") or "?")
        a = agg[k]
        a[0] += ((r.get("wwan_in") or 0) + (r.get("wwan_out") or 0)) / 1e6
        a[1] += ((r.get("wifi_in") or 0) + (r.get("wifi_out") or 0)) / 1e6
        f, l = (r.get("first_isodate") or "")[:19], (r.get("isodate") or "")[:19]
        a[2] = min(x for x in (a[2], f) if x) if (a[2] or f) else ""
        a[3] = max(a[3], l)
    ctx.con.executemany("insert into datausage values (?,?,?,?,?)",
                        [(k, round(v[0], 2), round(v[1], 2), v[2], v[3]) for k, v in agg.items()])
    # per-app per-day network activity (OS analytics) -> "which apps were used that day"
    for r in ctx.mvt_json("os_analytics_ad_daily"):
        _, day = ctx.local(r.get("ts"))
        mb = sum((r.get(k) or 0) for k in ("wifi_in", "wifi_out", "wwan_in", "wwan_out")) / 1e6
        if day and mb > 0:
            ctx.con.execute("insert into app_daily(day, app, net_mb) values (?,?,?) on conflict(day, app) "
                            "do update set net_mb = net_mb + excluded.net_mb", (day, ctx.name(r.get("package")), mb))


def permissions(ctx: Ctx):
    rows = []
    for r in ctx.mvt_json("tcc"):
        ts, _ = ctx.local(r.get("last_modified"))
        rows.append((ctx.name(r.get("client")), TCC.get(r.get("service"), (r.get("service") or "")
                     .replace("kTCCService", "")), int(str(r.get("auth_value")) in ALLOWED), ts))
    ctx.con.executemany("insert into permissions values (?,?,?,?)", rows)
    ctx.con.executemany("insert into location_clients values (?,?)",
                        [(ctx.name(r.get("package")), int(bool(r.get("isSystemService"))))
                         for r in ctx.mvt_json("locationd_clients") if r.get("package")])


def web(ctx: Ctx):
    rows = []
    for r in ctx.mvt_json("safari_history"):
        ts, day = ctx.local(r.get("isodate") or r.get("timestamp"))
        rows.append((ts, day, r.get("url"), "Safari history"))
    for r in ctx.mvt_json("safari_browser_state"):
        ts, day = ctx.local(r.get("last_viewed_timestamp"))
        rows.append((ts, day, r.get("tab_url"), "Safari open tab"))
    ctx.con.executemany("insert into web_history values (?,?,?,?)", rows)


def alerts(ctx: Ctx):
    n = 0
    for p in ctx.mvt.glob("*_detected.json"):
        module = p.stem.replace("_detected", "")
        try:
            items = json.loads(p.read_text())
        except ValueError:
            continue
        for it in items if isinstance(items, list) else [items]:
            ioc = ""
            if isinstance(it, dict):
                m = it.get("matched_indicator") or {}
                ioc = (m.get("value") if isinstance(m, dict) else str(m)) or ""
            ctx.con.execute("insert into alerts values (?,?,?)",
                            (module, ioc, json.dumps(it, default=str)[:2000]))
            n += 1
    at = ctx.mvt / "alerts_timeline.csv"
    if at.exists() and n == 0:
        with open(at, newline="") as f:
            for r in csv.DictReader(f):
                ctx.con.execute("insert into alerts values (?,?,?)",
                                (r.get("Plugin", ""), "", json.dumps(r)[:2000]))
                n += 1
    ctx.kv("scan", "alerts", n)
    info = ctx.mvt / "info.json"
    if info.exists():
        try:
            i = json.loads(info.read_text())
            ctx.kv("scan", "mvt_version", i.get("mvt_version"))
            ctx.kv("scan", "date", i.get("date"))
            ctx.kv("scan", "ioc_files", len(i.get("ioc_files") or []))
        except ValueError:
            pass
    log = ctx.mvt / "command.log"
    if log.exists():
        import re
        m = re.search(r"Loaded a total of ([\d,]+) unique indicators", log.read_text(errors="replace"))
        if m:
            ctx.kv("scan", "indicators", m.group(1).replace(",", ""))
    ctx.log(f"   spyware alerts: {n}")


def run(ctx: Ctx):
    apps(ctx)
    device_info(ctx)
    calls(ctx)
    messages(ctx)
    interactions(ctx)
    datausage(ctx)
    permissions(ctx)
    web(ctx)
    alerts(ctx)
