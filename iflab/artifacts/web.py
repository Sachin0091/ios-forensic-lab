"""Browsers: Safari, Chromium-based browsers, Brave, website data and cookies."""
import datetime as dt
from urllib.parse import parse_qs, urlsplit

from . import decode
from .engine import artifact, sql

CAT = "Web & search"
HIST = ["HomeDomain/Library/Safari/History.db", "*/Library/Safari/Profiles/*/History.db"]
TABS = "HomeDomain/Library/Safari/SafariTabs.db"

sql("safari_history", CAT, "Safari history", "Every Safari visit, including redirects and pages that failed to load.", HIST,
    """select v.visit_time, i.url, v.title, i.visit_count, case v.load_successful when 0 then 'Failed' else 'Loaded' end,
       case v.origin when 0 then 'This device' when 1 then 'Another iCloud device' else v.origin end,
       (select x.url from history_visits p join history_items x on x.id = p.history_item where p.id = v.redirect_source),
       (select x.url from history_visits p join history_items x on x.id = p.history_item where p.id = v.redirect_destination)
       from history_visits v join history_items i on i.id = v.history_item order by v.visit_time desc""",
    [("Visited", "t:apple"), "URL", "Title", "Visits to this page", "Result", "Device", "Redirected from", "Redirected to"])
sql("safari_deleted", CAT, "Deleted Safari history", "Records Safari keeps so deletions sync to other devices. They show when history was cleared, and sometimes the address.", HIST,
    "select end_time, start_time, url from history_tombstones order by end_time desc",
    [("Range end", "t:apple"), ("Range start", "t:apple"), "URL"], timeline="Safari history deleted")
sql("safari_tags", CAT, "Safari topics", "Topics Safari assigned to visited pages.", HIST,
    """select t.modification_timestamp, t.title, t.identifier, t.item_count, i.url from history_tags t left join history_items_to_tags j on j.tag_id = t.id
       left join history_items i on i.id = j.history_item""", [("Changed", "t:apple"), "Topic", "Identifier", "Pages", "URL"])
sql("safari_bookmarks", CAT, "Safari bookmarks", "Bookmarks, favorites and Reading List.", "HomeDomain/Library/Safari/Bookmarks.db",
    """select b.last_modified, b.title, b.url, p.title, b.hidden, b.deleted from bookmarks b left join bookmarks p on p.id = b.parent where b.url is not null and b.url != ''""",
    [("Changed", "t:auto"), "Title", "URL", "Folder", ("Hidden", "yes"), ("Deleted", "yes")])
sql("safari_tabs_open", CAT, "Safari open tabs", "Tabs open on this phone, including private ones.", "HomeDomain/Library/Safari/BrowserState.db",
    "select last_viewed_time, title, url, user_visible_url, private_browsing, opened_from_link from tabs order by 1 desc",
    [("Last viewed", "t:auto"), "Title", "URL", "Address shown", ("Private", "yes"), ("Opened from a link", "yes")])
sql("safari_tab_groups", CAT, "Safari tab groups", "Tabs saved in tab groups and profiles, including recently closed ones.", TABS,
    """select b.last_modified, b.title, b.url, p.title, b.date_closed, b.deleted from bookmarks b left join bookmarks p on p.id = b.parent
       where b.url is not null and b.url != ''""",
    [("Changed", "t:auto"), "Title", "URL", "Group", ("Closed", "t:auto"), ("Deleted", "yes")])

ENGINES = {"google.": "q", "bing.": "q", "duckduckgo.": "q", "yahoo.": "p", "ecosia.": "q", "yandex.": "text", "baidu.": "wd", "search.brave.": "q",
           "youtube.": "search_query", "amazon.": "k", "daraz.": "q", "ebay.": "_nkw", "wikipedia.": "search", "reddit.": "q", "facebook.": "q",
           "startpage.": "query", "maps.apple.": "q", "github.": "q", "linkedin.": "keywords"}


def search_term(url: str) -> tuple[str, str]:
    """(engine, term) when url is a results page of a known search engine or shop."""
    try:
        u = urlsplit(url)
        q = parse_qs(u.query)
    except ValueError:
        return "", ""
    host = "." + (u.hostname or "")
    for part, key in ENGINES.items():
        if "." + part in host and q.get(key):
            return part.strip("."), q[key][0].strip()
    return "", ""


@artifact("searches", CAT, "Web searches", "Search words taken from result pages in every browser's history.",
          [("Time", "t:auto"), "Search", "Site", "Browser", "URL"], timeline="Web search")
def searches(src):
    for f in src.files(*HIST):
        for t, u in src.query(f, "select v.visit_time, i.url from history_visits v join history_items i on i.id = v.history_item order by 1 desc"):
            site, term = search_term(u)
            if term:
                yield t + 978307200, term, site, "Safari", u
    for f in src.files("*/History"):
        for t, u in src.query(f, "select v.visit_time, u.url from visits v join urls u on u.id = v.url order by 1 desc"):
            site, term = search_term(u)
            if term:
                yield t / 1e6 - 11644473600, term, site, src.app(f.app), u


@artifact("safari_recent_searches", CAT, "Safari recent searches", "Searches Safari offers again in the address bar.", [("Time", "t:auto"), "Search"],
          timeline="Web search")
def recent(src):
    for f in src.files("*/Library/Preferences/com.apple.mobilesafari.plist"):
        for r in (src.plist(f) or {}).get("RecentWebSearches") or []:
            yield r.get("Date"), r.get("SearchString")


sql("safari_blocked", CAT, "Trackers blocked by Safari", "Tracking sites Safari blocked, and the pages they were on.",
    "*/Library/Safari/ContentBlockerStatistics.db",
    """select b.lastSeen, f.domain, t.domain from BlockedResources b left join FirstPartyDomains f on f.firstPartyDomainID = b.firstPartyDomainID
       left join ThirdPartyDomains t on t.thirdPartyDomainID = b.thirdPartyDomainID order by 1 desc""",
    [("Last seen", "t:auto"), "Page", "Tracker"])

OBS = "*/observations.db"


@artifact("web_domains", CAT, "Sites loaded in apps", "Every site Safari and in-app browsers loaded or contacted. This often outlives cleared history.",
          [("Last seen", "t:unix"), "Site", "App", ("You interacted", "yes"), ("Last interaction", "t:unix"), ("Known tracker", "yes")])
def web_domains(src):
    for f in src.files(OBS):
        for r in src.query(f, """select lastSeen, registrableDomain, hadUserInteraction, mostRecentUserInteractionTime, isPrevalent
                                 from ObservedDomains order by lastSeen desc"""):
            yield r[0], r[1], src.app(f.app), r[2], r[3], r[4]


@artifact("web_relations", CAT, "Site connections", "Which sites were loaded inside, or redirected to, other sites.",
          [("Updated", "t:unix"), "Site", "Relation", "Other site", "App"], search=False)
def relations(src):
    pairs = [("SubresourceUnderTopFrameDomains", "subresourceDomainID", "topFrameDomainID", "loaded on"),
             ("SubframeUnderTopFrameDomains", "subFrameDomainID", "topFrameDomainID", "framed on"),
             ("SubresourceUniqueRedirectsTo", "subresourceDomainID", "toDomainID", "redirected to"),
             ("SubresourceUniqueRedirectsFrom", "subresourceDomainID", "fromDomainID", "redirected from"),
             ("TopFrameUniqueRedirectsTo", "sourceDomainID", "toDomainID", "sent you to"),
             ("TopFrameUniqueRedirectsFrom", "targetDomainID", "fromDomainID", "reached from"),
             ("TopFrameLinkDecorationsFrom", "toDomainID", "fromDomainID", "opened by tracked link from"),
             ("TopFrameLoadedThirdPartyScripts", "topFrameDomainID", "subresourceDomainID", "ran scripts from"),
             ("StorageAccessUnderTopFrameDomains", "domainID", "topLevelDomainID", "allowed storage on")]
    for f in src.files(OBS):
        for t, a, b, word in pairs:
            for r in src.query(f, f"""select r.lastUpdated, x.registrableDomain, y.registrableDomain from {t} r
                    left join ObservedDomains x on x.domainID = r.{a} left join ObservedDomains y on y.domainID = r.{b}"""):
                yield r[0], r[1], word, r[2], src.app(f.app)


@artifact("web_days", CAT, "Days browsers were used", "Days on which each app's web engine was active.", ["Day", "App"], search=False)
def days(src):
    for f in src.files(OBS):
        for y, m, d in src.query(f, "select year, month, monthDay from OperatingDates order by 1 desc, 2 desc, 3 desc"):
            yield f"{y:04d}-{m + 1:02d}-{d:02d}", src.app(f.app)


@artifact("web_security_sites", CAT, "Sites with web protections", "Sites the web engine has stored a security decision for. Another record of sites opened in apps.",
          ["Site", "App", "Details"])
def security_sites(src):
    for f in src.files("*/EnhancedSecuritySites.db", "*/IsolatedSites.db"):
        for t in ("sites",):
            cols = [r[1] for r in src.query(f, f"select * from pragma_table_info('{t}')")]
            for r in src.query(f, f"select * from {t}"):
                d = dict(zip(cols, r))
                site = next((v for k, v in d.items() if isinstance(v, str) and "." in v), "")
                yield site, src.app(f.app), decode.dumps({k: v for k, v in d.items() if v != site})


@artifact("web_origins", CAT, "Website storage", "Sites that saved data inside an app's web view.", [("Changed", "t:unix"), "App", "Top site", "Site", "Kinds of data"])
def origins(src):
    import re
    folders = {}
    for f in src.files("*/WebsiteData/Default/*", "*/WebsiteDataStore/*/Origins/*"):
        parts = f.path.split("/")
        if parts[-1] == "origin":
            urls = re.findall(rb"https?|[a-z0-9-]+(?:\.[a-z0-9-]+)+", src.read(f))
            hosts = [u.decode() for u in urls if b"." in u]
            folders["/".join(parts[:-1])] = (f, hosts)
    kinds = {}
    for f in src.files("*/WebsiteData/Default/*", "*/WebsiteDataStore/*/Origins/*"):
        for k in folders:
            if f.path.startswith(k + "/") and not f.path.endswith("/origin"):
                kinds.setdefault(k, set()).add(f.path[len(k) + 1:].split("/")[0])
    for k, (f, h) in folders.items():
        src.use(f)
        yield f.mtime, src.app(f.app), h[0] if h else "", h[1] if len(h) > 1 else "", ", ".join(sorted(kinds.get(k, ())))


@artifact("web_location_asked", CAT, "Sites that asked for location", "Sites in web views that asked to use your location.",
          [("Asked", "t:auto"), "Site", "App", "Times"])
def geosites(src):
    for f in src.files("*/WebKit/GeolocationSites*.plist"):
        for site, v in (src.plist(f) or {}).items():
            v = v if isinstance(v, dict) else {}
            yield next((x for x in v.values() if isinstance(x, dt.datetime)), None), site, src.app(f.app), \
                next((x for x in v.values() if isinstance(x, int)), None)


@artifact("cookies", CAT, "Cookies", "Cookies saved by Safari and apps. The created time is when the cookie was last set.",
          [("Created", "t:apple"), ("Expires", "t:apple"), "Site", "Name", "Value", "App", "Path", "Flags"])
def cookies(src):
    for f in src.files("*.binarycookies"):
        try:
            for c, e, host, name, path, value, flags in decode.cookies(src.read(f)):
                yield c, e, host, name, value, src.app(f.app), path, flags
        except (ValueError, IndexError, Exception) as e:       # damaged file: keep what was read
            src.notes.append(f"{f.path}: {type(e).__name__}")


# ------------------------------------------------------------------ Chromium browsers (Chrome, Edge, Brave, Opera...)
@artifact("chrome_history", CAT, "Chrome and Edge history", "Visits in Chromium-based browsers.", [("Visited", "t:webkit"), "URL", "Title", "Visits", "Browser"])
def chrome_history(src):
    for f in src.files("*/History"):
        for r in src.query(f, """select v.visit_time, u.url, u.title, u.visit_count from visits v join urls u on u.id = v.url order by 1 desc"""):
            yield *r, src.app(f.app)


@artifact("chrome_searches", CAT, "Chrome and Edge searches", "Words typed into the address bar.", [("Time", "t:webkit"), "Search", "URL", "Browser"], timeline="Web search")
def chrome_searches(src):
    for f in src.files("*/History"):
        for r in src.query(f, "select u.last_visit_time, k.term, u.url from keyword_search_terms k join urls u on u.id = k.url_id"):
            yield *r, src.app(f.app)


@artifact("chrome_sites", CAT, "Most visited sites", "Top sites shown on the new tab page.", ["Rank", "Title", "URL", "Browser"])
def top_sites(src):
    for f in src.files("*/Top Sites"):
        for r in src.query(f, "select url_rank, title, url from top_sites order by 1"):
            yield *r, src.app(f.app)


@artifact("chrome_downloads", CAT, "Chrome downloads", "Files downloaded in Chromium-based browsers.", [("Started", "t:webkit"), "File", "Bytes", "URL", "Browser"])
def downloads(src):
    for f in src.files("*/History"):
        for r in src.query(f, "select d.start_time, d.target_path, d.total_bytes, coalesce(d.tab_url, d.referrer) from downloads d"):
            yield *r, src.app(f.app)


@artifact("chrome_logins", CAT, "Saved logins in browsers", "Sites and user names saved in Chromium-based browsers. Passwords stay encrypted.",
          [("Created", "t:webkit"), ("Last used", "t:webkit"), "Site", "User name", "Browser"])
def logins(src):
    for f in src.files("*/Login Data", "*/Login Data For Account"):
        for r in src.query(f, "select date_created, date_last_used, origin_url, username_value from logins"):
            yield *r, src.app(f.app)


@artifact("chrome_autofill", CAT, "Browser form entries", "Text typed into web forms.", [("Last used", "t:unix"), "Field", "Value", "Times", "Browser"])
def autofill(src):
    for f in src.files("*/Web Data"):
        for r in src.query(f, "select date_last_used, name, value, count from autofill"):
            yield *r, src.app(f.app)


@artifact("chrome_tabs", CAT, "Chrome and Brave open tabs", "Pages open in Chromium-based browsers, with each tab's back history.",
          [("Opened", "t:webkit"), "URL", "Title", "Referrer", "Window", "Browser"])
def chrome_tabs(src):
    for f in src.files("*/SessionStorage/*/data.pb"):
        window = "Incognito" if "/OTR/" in f.path else "Inactive" if "-Inactive/" in f.path else "Normal"
        yield from _entries(src.read(f), window, src.app(f.app), 0)


def _entries(b, window, app, depth):
    """Navigation entries: a message with 1 = URL, 3 = title, 4 = {1: time}. They sit at varying depths."""
    try:
        fields = decode.protobuf(b)
    except (ValueError, IndexError):
        return
    d = {}
    for n, w, v in fields:
        d.setdefault(n, v)
    if isinstance(d.get(1), bytes) and b"://" in d[1][:12] and isinstance(d.get(4), bytes):
        t = decode.pb_get(d[4], 1)
        ref = decode.pb_get(d[6], 1) if isinstance(d.get(6), bytes) else b""
        yield (t if isinstance(t, int) else None, d[1].decode("utf-8", "replace"),
               d[3].decode("utf-8", "replace") if isinstance(d.get(3), bytes) else "", ref.decode("utf-8", "replace") if isinstance(ref, bytes) else "",
               window, app)
    elif depth < 6:
        for _, w, v in fields:
            if w == 2 and len(v) > 8:
                yield from _entries(v, window, app, depth + 1)


BRAVE = "AppDomain-com.brave.ios.browser/Library/Application Support/Brave.sqlite"
sql("brave_tabs", CAT, "Brave tabs", "Open and recently closed tabs in Brave.", BRAVE,
    """select ZLASTUPDATED, ZTITLE, ZURL, case ZISPRIVATE when 1 then 'Private' else 'Open' end from ZSESSIONTAB
       union all select ZDATEADDED, ZTITLE, ZURL, 'Recently closed' from ZRECENTLYCLOSED order by 1 desc""",
    [("Time", "t:apple"), "Title", "URL", "State"], timeline="Brave tab")
sql("brave_searches", CAT, "Brave searches", "Recent searches in Brave.", BRAVE,
    "select ZDATEADDED, ZTEXT, ZWEBSITEURL from ZRECENTSEARCH order by 1 desc", [("Time", "t:apple"), "Search", "Website"], timeline="Web search")
sql("brave_blocked", CAT, "Trackers blocked by Brave", "Blocked trackers and the pages they were on, which also shows sites visited.", BRAVE,
    "select ZTIMESTAMP, ZDOMAIN, ZHOST from ZBLOCKEDRESOURCE order by 1 desc",
    [("Time", "t:apple"), "Page", "Blocked"])
sql("brave_sites", CAT, "Brave sites", "Sites Brave keeps settings or visit counts for.", BRAVE, "select ZURL, ZVISITS, ZTOPSITE from ZDOMAIN order by 2 desc",
    ["Site", "Visits", ("Top site", "yes")])
sql("siri_web", CAT, "Search suggestions used", "What was typed in Spotlight or Safari, and the suggestion that was chosen.",
    "*/EngagedCompletions/Cache.db", "select engagement_date, input, completion, transformed, client, score from completion_cache_engagement order by 1 desc",
    [("Time", "t:auto"), "Typed", "Chosen", "Interpreted as", "App", "Score"], timeline="Web search")
