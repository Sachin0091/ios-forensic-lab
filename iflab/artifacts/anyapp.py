"""Readers that work for any app, including apps this tool has never heard of. They recognise tables by their columns."""
import re

from . import decode
from .engine import artifact, quote

TEXT = re.compile(r"^_?z?(message_?|msg_?|chat_?)?(text|body|content|message|caption|plain_?text|snippet)(_?(text|body|content))?$", re.I)
TIME = re.compile(r"(date|time|stamp|created|sent|received|updated)", re.I)
NOT_TIME = re.compile(r"(zone|out|line|count|interval|duration|update_?time_?ms_?delta)$", re.I)
WHO = re.compile(r"^_?z?(sender|from|author|user|contact|participant|peer|jid|nick|display|screen|member|owner|recipient|to|chat|conversation|thread|room|channel|group)(_?(name|id|jid|title|uid|key))?$", re.I)
PLACE = re.compile(r"^_?z?(lat|latitude|lng|lon|long|longitude)$", re.I)
# storage with its own table elsewhere, or that never holds user messages
KNOWN = re.compile(r"(Contacts\.data|ChatStorage|sms\.db|observations\.db|EnhancedSecurity|IsolatedSites|/Cache\.db|FFLogger|google-app-measurement|google_analytics|firebase|"
                   r"httpstorages|tips-store|gqlData|AlternativeService|DataLibDataModel|crash|analytics|[Hh]eimdallr|telemetry|event_log|DelayedEvent|/AMDSQLite)", re.I)


def _databases(src):
    for f in src.all:
        if not f.domain.startswith("AppDomain") or f.app.startswith(("com.apple.", "group.com.apple.", "iOS ")) or KNOWN.search(f.path) or f.size < 4096:
            continue
        d = src.digests.get(f.fid)
        if (d[2] if d else decode.magic(f.local)) == "SQLite database":
            yield f


def _tables(src, f):
    for t in sorted(src.tables(f)):
        if t.startswith("sqlite_") or re.search(r"(_fts|_content|_segments|_segdir|_docsize|_idx|_data|_config|_stat)$", t):
            continue
        yield t, [r[1] for r in src.query(f, f"select * from pragma_table_info({quote(t)})")]


@artifact("any_messages", "Third-party apps", "Messages in other apps", "Tables in other apps that look like messages: a text column with a time and a person. Found automatically, "
          "so check the original table before relying on a row.",
          [("Time", "t:auto"), "App", "Text", "Person or chat", "Table", "Database"], timeline="Message in app")
def any_messages(src):
    for f in _databases(src):
        for t, cols in _tables(src, f):
            text = [c for c in cols if TEXT.match(c)]
            time = [c for c in cols if TIME.search(c) and not NOT_TIME.search(c)]
            who = [c for c in cols if WHO.match(c)]
            if not (text and time and who):
                continue
            q = f"""select {quote(time[0])}, {quote(text[0])}, {', '.join(quote(c) for c in who[:3])} from {quote(t)} where length({quote(text[0])}) > 1 limit 50000"""
            for r in src.query(f, q):
                body = r[1] if isinstance(r[1], str) else decode.blob_text(r[1]) if isinstance(r[1], bytes) else str(r[1])
                if body.startswith("<") and "bytes>" in body[:20]:
                    continue
                people = ", ".join(str(x) for x in r[2:] if x not in (None, "") and not isinstance(x, bytes))
                yield r[0], src.app(f.app), body[:5000], people, t, f.path


@artifact("any_places", "Location", "Coordinates in apps", "Tables in other apps that hold a latitude and longitude. Found automatically: a row can be a place shown on a map, not where the phone was.",
          [("Time", "t:auto"), "App", "Latitude", "Longitude", "Details", "Table", "Database"], timeline="")
def any_places(src):
    for f in _databases(src):
        for t, cols in _tables(src, f):
            lat = next((c for c in cols if PLACE.match(c) and "lat" in c.lower()), None)
            lon = next((c for c in cols if PLACE.match(c) and "l" in c.lower() and "lat" not in c.lower()), None)
            if not (lat and lon):
                continue
            time = next((c for c in cols if TIME.search(c) and not NOT_TIME.search(c)), None)
            name = [c for c in cols if re.search(r"(name|title|address|city)", c, re.I)][:3]
            sel = ", ".join([quote(time) if time else "null", quote(lat), quote(lon)] + [quote(c) for c in name])
            for r in src.query(f, f"select {sel} from {quote(t)} where {quote(lat)} between -90 and 90 and {quote(lat)} != 0 limit 50000"):
                yield r[0], src.app(f.app), r[1], r[2], ", ".join(str(x) for x in r[3:] if x not in (None, "")), t, f.path


@artifact("any_accounts", "Accounts & settings", "Names, emails and numbers in app settings", "Values in app settings that look like an email address, phone number or user name.",
          ["App", "Kind", "Value", "Setting", "File"])
def any_accounts(src):
    mail, phone = re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]{2,}$"), re.compile(r"^\+?\d[\d ()-]{7,17}\d$")
    key = re.compile(r"(user_?name|screen_?name|nick_?name|full_?name|first_?name|last_?name|display_?name|phone|mobile|msisdn|e_?mail)", re.I)
    seen, per_app = set(), {}
    for f in src.files("AppDomain*/Library/Preferences/*.plist"):
        if f.app.startswith(("com.apple.", "group.com.apple.")):
            continue
        d = src.plist(f)
        for k, v in decode.flatten(decode.simplify(d)) if isinstance(d, dict) else ():
            if not isinstance(v, str) or not 2 < len(v) < 120:
                continue
            last = k.rsplit(" > ", 1)[-1]
            kind = "Email" if mail.match(v) else "Phone number" if phone.match(v) and re.search(r"phone|mobile|msisdn|number", last, re.I) else \
                "Name" if key.search(last) and not v.startswith(("http", "{", "<")) and not v.isdigit() else ""
            if kind == "Name":
                per_app[f.app] = per_app.get(f.app, 0) + ((f.app, v) not in seen)
                if per_app[f.app] > 25:                      # a list of names, not the person's own
                    continue
            if kind and (f.app, v) not in seen:
                seen.add((f.app, v))
                yield src.app(f.app), kind, v, k[:200], f.path.rsplit("/", 1)[-1]
