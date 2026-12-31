"""Shared helpers for the analysis modules."""
import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

APPLE_EPOCH = 978307200  # 2001-01-01 00:00:00 UTC
GENERIC = {"com", "net", "org", "group", "share", "shared", "private", "container", "app", "ios",
           "extension", "widget", "widgetextension", "family", "common", "plugin", "apple"}

SCHEMA = """
CREATE TABLE kv(section TEXT, key TEXT, value TEXT, PRIMARY KEY(section, key));
CREATE TABLE files(file_id TEXT PRIMARY KEY, ts TEXT, day TEXT, app TEXT, domain TEXT,
                   path TEXT, size INTEGER, category TEXT);
CREATE TABLE domains(app TEXT PRIMARY KEY, kind TEXT, files INT, bytes INT, first TEXT, last TEXT, cats TEXT);
CREATE TABLE apps(bundle TEXT PRIMARY KEY, name TEXT, version TEXT, developer TEXT, genre TEXT,
                  purchased TEXT, first_seen TEXT, last_seen TEXT, files INT, bytes INT,
                  arrival TEXT, store TEXT);
CREATE TABLE events(ts TEXT, day TEXT, source TEXT, app TEXT, event TEXT, detail TEXT);
CREATE TABLE daily(day TEXT PRIMARY KEY, calls INT, talk_min REAL, sms INT, comm_in INT, comm_out INT,
                   session_opens INT, session_min REAL, steps INT, km REAL, crashes INT, files INT,
                   apps_active INT, web INT, screen_min REAL);
CREATE TABLE app_daily(day TEXT, app TEXT, files INT DEFAULT 0, interactions INT DEFAULT 0,
                       net_mb REAL DEFAULT 0, opens INT DEFAULT 0, session_min REAL DEFAULT 0,
                       screen_min REAL DEFAULT 0, PRIMARY KEY(day, app));
CREATE TABLE sessions(app TEXT, start TEXT, day TEXT, hour INT, seconds REAL);
CREATE TABLE calls(ts TEXT, day TEXT, number TEXT, duration REAL, provider TEXT, location TEXT);
CREATE TABLE messages(id INT, ts TEXT, day TEXT, chat TEXT, handle TEXT, service TEXT,
                      from_me INT, text TEXT, attachments INT);
CREATE TABLE interactions(ts TEXT, day TEXT, app TEXT, direction TEXT, target TEXT);
CREATE TABLE datausage(app TEXT, wwan_mb REAL, wifi_mb REAL, first TEXT, last TEXT);
CREATE TABLE permissions(app TEXT, service TEXT, allowed INT, ts TEXT);
CREATE TABLE location_clients(app TEXT, system INT);
CREATE TABLE web_history(ts TEXT, day TEXT, url TEXT, source TEXT);
CREATE TABLE health_daily(day TEXT PRIMARY KEY, steps INT, km REAL, flights INT, kcal INT,
                          exercise_min INT, cycling_km REAL);
CREATE TABLE health_types(name TEXT, samples INT, first TEXT, last TEXT);
CREATE TABLE health_sources(name TEXT);
CREATE TABLE workouts(id INT PRIMARY KEY, activity TEXT, start TEXT, end TEXT, day TEXT, minutes REAL,
                      km REAL, route_id INT);
CREATE TABLE routes(id INT PRIMARY KEY, workout_id INT, activity TEXT, start TEXT, end TEXT, day TEXT,
                    points INT, km REAL, minutes REAL, min_lat REAL, min_lon REAL, max_lat REAL, max_lon REAL,
                    source TEXT);
CREATE TABLE route_points(route_id INT, ts TEXT, lat REAL, lon REAL, alt REAL, speed REAL, accuracy REAL);
CREATE TABLE crashes(ts TEXT, day TEXT, process TEXT, kind TEXT, file TEXT);
CREATE TABLE message_stores(app TEXT, store TEXT, status TEXT, files INT, mb REAL, note TEXT);
CREATE TABLE findings(severity TEXT, title TEXT, detail TEXT, module TEXT);
CREATE TABLE alerts(module TEXT, ioc TEXT, detail TEXT);
CREATE TABLE photos(id INT PRIMARY KEY, ts TEXT, day TEXT, added TEXT, modified TEXT, media TEXT, filename TEXT,
                    original_name TEXT, uti TEXT, directory TEXT, lat REAL, lon REAL, trashed INT, trashed_at TEXT,
                    hidden INT, favorite INT, width INT, height INT, duration REAL, source TEXT, size INT,
                    views INT, shares INT, file_id TEXT, thumb_id TEXT, uuid TEXT);
CREATE TABLE contacts(id INT PRIMARY KEY, name TEXT, org TEXT, phones TEXT, emails TEXT, created TEXT,
                      modified TEXT, has_note INT);
CREATE TABLE contact_points(contact_id INT, kind TEXT, label TEXT, value TEXT);
CREATE TABLE people(key TEXT PRIMARY KEY, name TEXT, is_contact INT, identifiers TEXT, calls INT, call_min REAL,
                    sms_in INT, sms_out INT, app_in INT, app_out INT, apps TEXT, first TEXT, last TEXT, total INT);
CREATE TABLE wifi(ssid TEXT, status TEXT, added TEXT, joined_user TEXT, joined_system TEXT, last_discovered TEXT,
                  last_associated TEXT, updated TEXT, hidden INT, security TEXT, bssids INT, add_reason TEXT,
                  hotspot INT, public INT);
CREATE TABLE bluetooth(name TEXT, address TEXT, kind TEXT, last_seen TEXT, last_connected TEXT);
CREATE TABLE accounts(type TEXT, username TEXT, description TEXT, created TEXT, owner TEXT, active INT, type_id TEXT);
CREATE TABLE notes(id INT, title TEXT, folder TEXT, ts TEXT, day TEXT, modified TEXT, locked INT, deleted INT, body TEXT);
CREATE TABLE calendar(ts TEXT, day TEXT, end TEXT, title TEXT, calendar TEXT, location TEXT, all_day INT, created TEXT);
CREATE TABLE voicemail(ts TEXT, day TEXT, sender TEXT, callback TEXT, duration REAL, trashed TEXT);
CREATE TABLE keychain(kind TEXT, cls TEXT, agrp TEXT, service TEXT, account TEXT, label TEXT, server TEXT,
                      protocol TEXT, created TEXT, modified TEXT, secret_len INT, secret_kind TEXT, secret TEXT, status TEXT);
CREATE TABLE recovered_dbs(label TEXT, domain TEXT, path TEXT, bytes INT, free_pages INT, carved_bytes INT,
                           strings INT, wal INT);
CREATE TABLE recovered(label TEXT, path TEXT, region TEXT, page INT, offset INT, kind TEXT, text TEXT);
CREATE TABLE sd_app_usage(ts TEXT, day TEXT, hour INT, app TEXT, bundle TEXT, screen_s REAL, background_s REAL,
                          period TEXT);
CREATE TABLE sd_foreground(start TEXT, day TEXT, app TEXT, bundle TEXT, seconds REAL);
CREATE TABLE sd_screen(ts TEXT, day TEXT, state TEXT);
CREATE TABLE sd_battery(ts TEXT, level REAL, charging INT);
CREATE TABLE sd_notifications(app TEXT, bundle TEXT, count INT, first TEXT, last TEXT);
CREATE TABLE sd_installs(ts TEXT, day TEXT, action TEXT, app TEXT, bundle TEXT, detail TEXT);
CREATE TABLE sd_shutdown(ts TEXT, day TEXT, pid INT, path TEXT, flag INT);
CREATE TABLE sd_processes(pid TEXT, user TEXT, path TEXT, command TEXT, flag INT);
CREATE INDEX ix_events_ts ON events(ts);
CREATE INDEX ix_events_day ON events(day);
CREATE INDEX ix_files_app ON files(app);
CREATE INDEX ix_files_day ON files(day);
CREATE INDEX ix_app_daily_app ON app_daily(app);
CREATE INDEX ix_msg_chat ON messages(chat);
CREATE INDEX ix_route_points ON route_points(route_id);
"""


def app_of(domain: str) -> str:
    for p in ("AppDomainPlugin-", "AppDomainGroup-", "AppDomain-"):
        if domain.startswith(p):
            return domain[len(p):]
    return "iOS system (" + domain + ")"


def to_utc(v, unit: str = "auto") -> datetime | None:
    """Parse ISO strings and epoch numbers (s / ms / us, Unix or Apple epoch)."""
    if v is None or v == "":
        return None
    try:
        if isinstance(v, datetime):
            return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        if isinstance(v, (int, float)) or str(v).replace(".", "", 1).lstrip("-").isdigit():
            x = float(v)
            if unit == "apple":
                x += APPLE_EPOCH
            elif x > 1e17:
                x /= 1e9
            elif x > 1e14:
                x /= 1e6
            elif x > 1e11:
                x /= 1e3
            if x <= 0:
                return None
            return datetime.fromtimestamp(x, timezone.utc)
        s = str(v).strip().replace("Z", "+00:00")
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def now_limit() -> datetime:
    """Timestamps later than this are treated as bogus (computed per call: the server may run for weeks)."""
    return datetime.now(timezone.utc) + timedelta(days=2)


class Ctx:
    """Everything an analysis module needs."""

    def __init__(self, case, con: sqlite3.Connection, log):
        self.case = case
        self.con = con
        self.log = log
        self.root: Path = case.decrypted_dir
        self.mvt: Path = case.mvt_dir
        tz = case.meta.get("timezone")
        try:
            self.tz = ZoneInfo(tz) if tz else datetime.now().astimezone().tzinfo
        except Exception:
            self.tz = datetime.now().astimezone().tzinfo
        self.now_limit = now_limit()
        self.names: dict[str, str] = {}
        self._mvt_cache: dict[str, list] = {}

    # -- time helpers (everything is stored as local ISO time of the phone's time zone)
    def local(self, v, unit="auto") -> tuple[str, str]:
        d = to_utc(v, unit)
        if not d or d.year < 2000 or d > self.now_limit:
            return "", ""
        loc = d.astimezone(self.tz)
        return loc.strftime("%Y-%m-%d %H:%M:%S"), loc.strftime("%Y-%m-%d")

    # -- backup file access
    def path(self, domain: str, rel: str) -> Path | None:
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        p = self.root / fid[:2] / fid
        return p if p.exists() else None

    def find(self, like: str, domain_like: str = "%") -> list[tuple[str, str, Path]]:
        rows = self.con.execute(
            "select file_id, domain, path from files where path like ? and domain like ?", (like, domain_like))
        out = []
        for fid, dom, rel in rows:
            p = self.root / fid[:2] / fid
            if p.exists():
                out.append((dom, rel, p))
        return out

    # -- mvt results
    def mvt_json(self, name: str) -> list:
        if name not in self._mvt_cache:
            p = self.mvt / f"{name}.json"
            try:
                data = json.loads(p.read_text()) if p.exists() else []
            except (ValueError, OSError):
                data = []
            self._mvt_cache[name] = data
        return self._mvt_cache[name]

    def name(self, bundle: str | None) -> str:
        if not bundle:
            return "?"
        if bundle in self.names:
            return self.names[bundle]
        for k, v in self.names.items():
            if bundle.startswith(k + ".") or bundle.endswith("." + k):
                return v
        # group containers / extensions: match on the distinctive tokens of the identifier
        toks = {t.lower() for t in bundle.split(".") if t.lower() not in GENERIC and len(t) > 2}
        best, score = None, 0
        for k, v in self.names.items():
            kt = {t.lower() for t in k.split(".") if t.lower() not in GENERIC}
            s = len(toks & kt)
            if s > score:
                best, score = v, s
        return best if best else bundle

    def kv(self, section: str, key: str, value):
        if value is None or value == "":
            return
        if isinstance(value, (dict, list)):
            value = json.dumps(value, default=str)
        self.con.execute("insert or replace into kv values (?,?,?)", (section, key, str(value)))


def open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
