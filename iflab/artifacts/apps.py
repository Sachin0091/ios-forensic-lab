"""Third-party apps, and generic readers for the storage formats many apps share."""
import json
import re

from . import decode
from .engine import artifact, sql

CAT = "Third-party apps"
VIBER = "*/com.viber/database/Contacts.data"
WA = "*/"

sql("viber_messages", CAT, "Viber messages", "Viber chats with sender, text, attachments and shared locations.", VIBER,
    """select m.ZDATE, coalesce(c.ZNAME, i.ZDISPLAYFULLNAME, i.ZNAME), case when m.ZSTATE in ('send', 'delivered', 'seen', 'sending') or m.ZPHONENUMINDEX is null then 'Sent' else 'Received' end,
       coalesce(s.ZDISPLAYFULLNAME, s.ZNAME), (select group_concat(p.ZPHONE, ', ') from ZPHONENUMBER p where p.ZMEMBER = s.Z_PK), m.ZTEXT, m.ZSTATE, a.ZTYPE, a.ZNAME, l.ZLATITUDE, l.ZLONGITUDE,
       m.ZCALLTYPE, m.ZCALLDURATION, m.ZLIKESCOUNT, m.ZTIMEBOMBTIMESTAMP, m.ZSTATEDATE, m.ZBEINGDELETED, m.ZSYSTEMTYPE
       from ZVIBERMESSAGE m left join ZCONVERSATION c on c.Z_PK = m.ZCONVERSATION left join ZMEMBER s on s.Z_PK = m.ZPHONENUMINDEX left join ZMEMBER i on i.Z_PK = c.ZINTERLOCUTOR
       left join ZATTACHMENT a on a.Z_PK = m.ZATTACHMENT left join ZVIBERLOCATION l on l.Z_PK = m.ZLOCATION order by m.ZDATE desc""",
    [("Time", "t:apple"), "Chat", "Direction", "Sender", "Sender number", "Text", "State", "Attachment", "File", "Latitude", "Longitude", "Call type", "Call seconds", "Likes",
     ("Disappears", "t:apple"), ("State time", "t:apple"), ("Being deleted", "yes"), "System message"], timeline="Viber")
sql("viber_contacts", CAT, "Viber people", "Everyone Viber knows: contacts and members of your groups.", VIBER,
    """select coalesce(m.ZDISPLAYFULLNAME, m.ZNAME), (select group_concat(distinct p.ZPHONE) from ZPHONENUMBER p where p.ZMEMBER = m.Z_PK), m.ZREGISTRATIONDATE,
       m.ZUNREGISTRATIONDATE, m.ZISBLOCKED, m.ZMEMBERID, m.ZDATEOFBIRTH from ZMEMBER m""",
    ["Name", "Numbers", ("Joined Viber", "t:apple"), ("Left Viber", "t:apple"), ("Blocked", "yes"), "Viber id", "Birthday"])
sql("viber_address_book", CAT, "Viber address book", "The phone's contacts as copied by Viber. It can still hold contacts deleted from the phone.", VIBER,
    """select c.ZMAINNAME, c.ZPREFIXNAME, c.ZSUFFIXNAME, (select group_concat(distinct p.ZPHONE) from Z_1MEMBERS j join ZPHONENUMBER p on p.ZMEMBER = j.Z_10MEMBERS
       where j.Z_1ABCONTACTS = c.Z_PK), case c.ZISVIBERICON when 1 then 'yes' else '' end from ZABCONTACT c order by 1""",
    ["Name", "First name", "Last name", "Numbers on Viber", "Uses Viber"])
sql("viber_chats", CAT, "Viber chats", "Chats and groups with message counts.", VIBER,
    """select max(m.ZDATE), min(m.ZDATE), coalesce(c.ZNAME, i.ZDISPLAYFULLNAME, i.ZNAME), count(m.Z_PK), (select group_concat(coalesce(p.ZDISPLAYFULLNAME, p.ZNAME), ', ')
       from Z_5PHONENUMINDEXES j join ZMEMBER p on p.Z_PK = j.Z_10PHONENUMINDEXES where j.Z_5CONVERSATIONS = c.Z_PK) from ZCONVERSATION c
       left join ZVIBERMESSAGE m on m.ZCONVERSATION = c.Z_PK left join ZMEMBER i on i.Z_PK = c.ZINTERLOCUTOR group by c.Z_PK order by 1 desc""",
    [("Last message", "t:apple"), ("First message", "t:apple"), "Chat", "Messages", "Members"])
sql("viber_calls", CAT, "Viber calls", "Calls in Viber's Recents list.", VIBER,
    """select r.ZDATE, r.ZCALLTYPE, l.ZPHONENUMBER, r.ZDURATION from ZRECENT r left join ZRECENTSLINE l on l.Z_PK = r.ZRECENTSLINE order by 1 desc""",
    [("Time", "t:apple"), "Kind", "Number", "Seconds"], timeline="Viber call")

sql("whatsapp_messages", CAT, "WhatsApp messages", "WhatsApp chats. Present only if WhatsApp's own storage is part of the backup.", WA + "ChatStorage.sqlite",
    """select m.ZMESSAGEDATE, s.ZPARTNERNAME, case m.ZISFROMME when 1 then 'Sent' else 'Received' end, coalesce(g.ZCONTACTNAME, m.ZPUSHNAME), coalesce(g.ZMEMBERJID, m.ZFROMJID), m.ZTEXT,
       i.ZMEDIALOCALPATH, i.ZTITLE, i.ZLATITUDE, i.ZLONGITUDE, m.ZSTARRED, m.ZMESSAGETYPE from ZWAMESSAGE m left join ZWACHATSESSION s on s.Z_PK = m.ZCHATSESSION
       left join ZWAGROUPMEMBER g on g.Z_PK = m.ZGROUPMEMBER left join ZWAMEDIAITEM i on i.Z_PK = m.ZMEDIAITEM order by 1 desc""",
    [("Time", "t:apple"), "Chat", "Direction", "Sender", "Sender id", "Text", "File", "Caption", "Latitude", "Longitude", ("Starred", "yes"), "Type code"], timeline="WhatsApp")
sql("whatsapp_calls", CAT, "WhatsApp calls", "WhatsApp call log.", WA + "CallHistory.sqlite",
    "select ZDATE, ZGROUPJIDSTRING, ZDURATION, ZOUTCOME, ZCALLIDSTRING from ZWACDCALLEVENT order by 1 desc", [("Time", "t:apple"), "Group", "Seconds", "Outcome code", "Call id"], timeline="WhatsApp call")


@artifact("chatgpt", CAT, "ChatGPT conversations", "Messages stored by the ChatGPT app.", [("Time", "t:auto"), "Conversation", "Author", "Text", "Model"], timeline="ChatGPT")
def chatgpt(src):
    for f in src.files("*/Library/Application Support/*conversations-*.json"):
        if "conversations" not in f.path:
            continue
        d = src.json(f)
        for c in d if isinstance(d, list) else [d]:
            if not isinstance(c, dict):
                continue
            nodes = (c.get("tree") or {}).get("storage") or c.get("mapping") or {}
            nodes = nodes.values() if isinstance(nodes, dict) else nodes
            for n in nodes:
                n = n if isinstance(n, dict) else {}
                m = n.get("content") if isinstance(n.get("content"), dict) and "author" in n["content"] else n.get("message") or n
                body = m.get("content") if isinstance(m.get("content"), dict) else {}
                parts = body.get("parts") or [body.get("text") or body.get("model_set_context") or ""]
                text = "\n".join(p if isinstance(p, str) else json.dumps(p, ensure_ascii=False) for p in parts)
                if text:
                    t = m.get("create_time")
                    yield (t or n.get("created_at"), c.get("title"), (m.get("author") or {}).get("role"), text,
                           (m.get("metadata") or {}).get("model_slug"))


@artifact("calculator", "App activity", "Calculator history", "Calculations kept by the Calculator app.", [("Time", "t:apple"), "Calculation", "Result", "Mode", "From unit", "To unit"], timeline="Calculation")
def calculator(src):
    for f in src.files("AppDomain-com.apple.calculator/Library/Application Support/default.store"):
        cols = [r[1] for r in src.query(f, "select * from pragma_table_info('ZHISTORYRECORD')")]
        for r in src.query(f, "select * from ZHISTORYRECORD order by Z_PK desc"):
            d = {k: decode.simplify(v) for k, v in zip(cols, r) if not k.startswith("Z_") and v is not None}
            yield d.get("ZTIMESTAMP"), d.get("ZINPUTVALUE"), d.get("ZRESULTVALUE"), d.get("ZMODE"), d.get("ZINPUTUNITID"), d.get("ZRESULTUNITID")


sql("youtube_offline", CAT, "YouTube downloads", "Videos known to YouTube's offline library.", "*/com.google.ios.youtube*/DataLibDataModel.sqlite",
    "select null, ZTITLE, ZVIDEOID from ZYTOFFLINEVIDEOENTITY", [("Time", "t:apple"), "Title", "Video id"])


@artifact("netflix", CAT, "Netflix titles and progress", "Titles, profiles and viewing positions cached by Netflix.", ["Record", "Title", "Position (s)", "Type", "Details"])
def netflix(src):
    seen = set()
    for f in src.files("*/gqlData/*.db"):
        cols = [r[1] for r in src.query(f, "select * from pragma_table_info('records')")]
        key = "key" if "key" in cols else cols[1] if len(cols) > 1 else None
        val = "record" if "record" in cols else cols[-1] if cols else None
        if not key or key == val:
            continue
        for k, raw in src.query(f, f"select {key}, {val} from records"):
            try:
                d = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(d, dict) or k in seen:
                continue
            flat = dict(decode.flatten(d))
            title = next((v for n, v in flat.items() if isinstance(v, str) and n.split("(")[0].rsplit(" > ", 1)[-1] in ("title", "name", "profileName", "displayString")), "")
            pos = next((v for n, v in flat.items() if re.search(r"bookmark|position", n, re.I) and isinstance(v, (int, float)) and not isinstance(v, bool)), None)
            if title or pos:
                seen.add(k)
                yield k, title, pos, d.get("__typename"), d


# ------------------------------------------------------------------ shared storage formats
@artifact("mmkv", CAT, "App key-value stores (MMKV)", "Settings and cached data in MMKV files. The file keeps overwritten values, which are marked.",
          ["App", "Store", "Key", "Value", ("Current", "yes")])
def mmkv(src):
    for f in src.files("*/mmkv/*", "*/MMappedKV/*", "*/*MMKV/*"):
        if f.path.endswith(".crc") or f.size > 60_000_000:
            continue
        for k, v, live in decode.mmkv(src.read(f)):
            s = decode.mmkv_value(v)
            yield src.app(f.app), f.path.rsplit("/", 1)[-1], k, s[:4000] if isinstance(s, str) else s, live


@artifact("react_storage", CAT, "React Native storage", "Data saved by apps built with React Native.", ["App", "Key", "Value"])
def react(src):
    for f in src.files("*/RCTAsyncLocalStorage*/manifest.json"):
        folder = f.path.rsplit("/", 1)[0]
        import hashlib
        for k, v in (src.json(f) or {}).items():
            if v is None:                                   # long values are kept in a file named by the key's MD5
                g = src.by.get(f"{f.domain}/{folder}/{hashlib.md5(k.encode()).hexdigest()}")
                v = g.local.read_text(errors="replace") if g else ""
            yield src.app(f.app), k, str(v)[:4000]


@artifact("app_events", CAT, "Analytics events in apps", "Usage events that apps queued for their analytics services (Mixpanel, CleverTap, Google).",
          [("Time", "t:auto"), "App", "Event", "Details", "Service"], timeline="App event")
def app_events(src):
    for f in src.files("*_MPDB.sqlite"):
        for t in src.tables(f):
            if t.endswith("_events"):
                for raw, ts in src.query(f, f'select data, time from "{t}"'):
                    d = _json(raw)
                    yield (d.get("properties") or {}).get("time") or ts, src.app(f.app), d.get("event"), d.get("properties"), "Mixpanel"
    for f in src.files("*/CleverTap-Events.db"):
        for r in src.query(f, "select * from CTUserEventLogs"):
            cols = [x[1] for x in src.query(f, "select * from pragma_table_info('CTUserEventLogs')")]
            d = dict(zip(cols, r))
            yield d.get("lastTs"), src.app(f.app), d.get("normalizedEventName") or d.get("eventName"), {k: v for k, v in d.items() if k != "deviceID"}, "CleverTap"
    for f in src.files("*google-app-measurement.sql"):
        for r in src.query(f, "select last_fire_timestamp, name, lifetime_count, app_id from events"):
            yield r[0], src.app(f.app), r[1], {"count": r[2], "app_id": r[3]}, "Google"


def _json(raw) -> dict:
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


@artifact("cached_urls", CAT, "Images and pages cached by apps", "Addresses of images and web requests apps cached. They show what was viewed.",
          [("Saved", "t:auto"), "App", "URL", "Site", "File"])
def cached_urls(src):
    for f in src.files("*/libCachedImageData.db", "*/nmbbanner*.db", "*/*CachedImage*.db"):
        for r in src.query(f, "select touched, url, relativePath from cacheObject order by 1 desc"):
            yield r[0], src.app(f.app), r[1], decode.hostname(r[1]), r[2]
    for f in src.files("*/Cache.db"):
        for r in src.query(f, "select time_stamp, request_key from cfurl_cache_response order by 1 desc"):
            yield r[0], src.app(f.app), r[1], decode.hostname(r[1]), ""


@artifact("shell_history", CAT, "Terminal commands", "Commands typed in terminal apps such as iSH and a-Shell.", ["App", "Number", "Command"])
def shell(src):
    for f in src.files("*/.ash_history", "*/.bash_history", "*/.zsh_history", "*/.history", "*/root/.ash_history"):
        for i, line in enumerate(src.read(f).decode("utf-8", "replace").splitlines(), 1):
            if line.strip():
                yield src.app(f.app), i, line
