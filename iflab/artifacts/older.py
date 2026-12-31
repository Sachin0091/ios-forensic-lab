"""Data that only older iOS versions keep, and data that only full file system images contain (backups leave it out)."""
from .engine import artifact, sql

FFS = " Only in full file system images."


@artifact("safari_history_old", "Web & search", "Safari history (iOS 7 and earlier)", "Pages in the older Safari history file.",
          [("Last visited", "t:apple"), "URL", "Title", "Visits"], timeline="Web")
def safari_old(src):
    for f in src.files("HomeDomain/Library/Safari/History.plist"):
        for w in (src.plist(f) or {}).get("WebHistoryDates") or []:
            t = str(w.get("lastVisitedDate") or "")
            yield float(t) if t.replace(".", "", 1).isdigit() else None, w.get(""), w.get("title"), w.get("visitCount")


@artifact("safari_tabs_old", "Web & search", "Safari open tabs (older iOS)", "Tabs open when the phone was last used.",
          [("Last viewed", "t:auto"), "Title", "URL", ("Private", "yes")])
def tabs_old(src):
    for f in src.files("*/Library/Safari/SuspendState*.plist", "*/com.apple.mobilesafari/SuspendState*.plist"):
        for d in (src.plist(f) or {}).get("SafariStateDocuments") or []:
            t = d.get("SafariStateDocumentLastViewedTime")
            yield t, d.get("SafariStateDocumentTitle"), d.get("SafariStateDocumentURL"), "Private" in f.path


@artifact("wifi_old", "Network & connections", "Wi-Fi networks (iOS 15 and earlier)", "Known networks from the older Wi-Fi settings file.",
          [("Last joined", "t:auto"), ("Joined automatically", "t:auto"), ("Changed", "t:auto"), "Network", "BSSID", "Security", ("Hidden", "yes")], timeline="Wi-Fi joined")
def wifi_old(src):
    for f in src.files("SystemPreferencesDomain/SystemConfiguration/com.apple.wifi.plist", "*com.apple.wifi-networks.plist.backup"):
        d = src.plist(f) or {}
        for key in ("List of known networks", "values"):
            v = d.get(key) or []
            for n in v.values() if isinstance(v, dict) else v:
                if isinstance(n, dict):
                    s = n.get("SSID_STR") or n.get("SSID")
                    yield (n.get("lastJoined") or n.get("JoinedByUserAt"), n.get("lastAutoJoined") or n.get("JoinedBySystemAt"), n.get("lastUpdated") or n.get("UpdatedAt"),
                           s.decode("utf-8", "replace") if isinstance(s, bytes) else s, n.get("BSSID"), n.get("SecurityMode") or n.get("SupportedSecurityTypes"), n.get("HIDDEN_NETWORK"))


sql("cell_locations", "Location", "Cell towers seen", "Cell tower positions cached by the phone. They show the area, not the phone's exact place. In backups of iOS 4, and in full file system images.",
    ["*/locationd/consolidated.db", "*/locationd/cache_encryptedA.db", "*/locationd/cache_encryptedB.db"],
    ["select Timestamp, Latitude, Longitude, HorizontalAccuracy, MCC || '-' || MNC || '-' || TAC || '-' || CI from LteCellLocation order by 1 desc",
     "select Timestamp, Latitude, Longitude, HorizontalAccuracy, MCC || '-' || MNC || '-' || LAC || '-' || CI from CellLocation order by 1 desc"],
    [("Time", "t:apple"), "Latitude", "Longitude", "Accuracy (m)", "Cell"], timeline="Cell tower", search=False)
sql("wifi_locations", "Location", "Wi-Fi points seen", "Positions of Wi-Fi routers near the phone, cached for location." + FFS,
    ["*/locationd/consolidated.db", "*/locationd/cache_encryptedB.db"],
    "select Timestamp, Latitude, Longitude, HorizontalAccuracy, MAC, Channel from WifiLocation order by 1 desc",
    [("Time", "t:apple"), "Latitude", "Longitude", "Accuracy (m)", "Router", "Channel"], search=False)
sql("routine_places", "Location", "Significant locations", "Places iOS learned the phone stayed at, with arrival and departure." + FFS, ["*/Local.sqlite", "*/Cloud-V2.sqlite", "*/Cloud.sqlite"],
    ["""select v.ZENTRYDATE, v.ZEXITDATE, l.ZPLACELATITUDE, l.ZPLACELONGITUDE, round((v.ZEXITDATE - v.ZENTRYDATE) / 60), v.ZDATAPOINTCOUNT
        from ZRTLEARNEDLOCATIONOFINTERESTVISITMO v left join (select Z_PK, ZLOCATIONLATITUDE ZPLACELATITUDE, ZLOCATIONLONGITUDE ZPLACELONGITUDE
        from ZRTLEARNEDLOCATIONOFINTERESTMO) l on l.Z_PK = v.ZLOCATIONOFINTEREST order by 1 desc""",
     "select ZENTRYDATE, ZEXITDATE, ZLOCATIONLATITUDE, ZLOCATIONLONGITUDE, round((ZEXITDATE - ZENTRYDATE) / 60), ZDATAPOINTCOUNT from ZRTLEARNEDVISITMO order by 1 desc"],
    [("Arrived", "t:apple"), ("Left", "t:apple"), "Latitude", "Longitude", "Minutes", "Data points"], timeline="Significant location")
sql("location_points", "Location", "Location history", "Positions recorded by the location service." + FFS, "*/Cache.sqlite",
    "select ZTIMESTAMP, ZLATITUDE, ZLONGITUDE, ZHORIZONTALACCURACY, round(ZSPEED * 3.6, 1), ZALTITUDE, ZCOURSE from ZRTCLLOCATIONMO order by 1 desc",
    [("Time", "t:apple"), "Latitude", "Longitude", "Accuracy (m)", "Speed (km/h)", "Altitude (m)", "Course"], search=False)

KC = "*/knowledgeC.db"
KINDS = {"/app/inFocus": "App on screen", "/app/usage": "App use", "/app/install": "App installed", "/app/activity": "App activity", "/app/webUsage": "Website use",
         "/app/mediaUsage": "Media played", "/media/nowPlaying": "Now playing", "/display/isBacklit": "Screen lit", "/device/isLocked": "Phone locked",
         "/device/isPluggedIn": "Plugged in", "/device/batteryPercentage": "Battery level", "/audio/outputRoute": "Audio output", "/bluetooth/isConnected": "Bluetooth connected",
         "/carplay/isConnected": "CarPlay connected", "/notification/usage": "Notification", "/safari/history": "Safari page", "/app/intents": "Siri or app action",
         "/widgets/viewed": "Widget viewed", "/inferred/motion": "Movement", "/wifi/connection": "Wi-Fi connected"}


@artifact("knowledge", "App activity", "Phone activity log", "What was on screen, lock and unlock, charging, media, Bluetooth and more, for about the last four weeks." + FFS,
          [("Start", "t:apple"), ("End", "t:apple"), "What", "App / value", "Seconds", "Website or title", "Time zone offset (h)"], timeline="Phone activity", search=False)
def knowledge(src):
    for f in src.files(KC):
        for r in src.query(f, """select o.ZSTARTDATE, o.ZENDDATE, o.ZSTREAMNAME, coalesce(o.ZVALUESTRING, o.ZVALUEINTEGER, o.ZVALUEDOUBLE), o.ZENDDATE - o.ZSTARTDATE,
                coalesce(m.Z_DKDIGITALHEALTHMETADATAKEY__WEBPAGEURL, m.Z_DKSAFARIHISTORYMETADATAKEY__TITLE, m.Z_DKNOWPLAYINGMETADATAKEY__TITLE), o.ZSECONDSFROMGMT / 3600.0
                from ZOBJECT o left join ZSTRUCTUREDMETADATA m on m.Z_PK = o.ZSTRUCTUREDMETADATA where o.ZSTREAMNAME is not null order by o.ZSTARTDATE desc"""):
            v = src.app(r[3]) if isinstance(r[3], str) and r[2].startswith(("/app", "/media", "/notification")) else r[3]
            yield r[0], r[1], KINDS.get(r[2], r[2]), v, round(r[4] or 0, 1), r[5], r[6]


sql("healthy_usage", "App activity", "Screen Time totals", "Usage per app and hour from Screen Time." + FFS, "*/RMAdminStore-*.sqlite",
    """select b.ZSTARTDATE, coalesce(t.ZBUNDLEIDENTIFIER, t.ZDOMAIN), t.ZTOTALTIMEINSECONDS, u.ZDEVICE from ZUSAGETIMEDITEM t join ZUSAGECATEGORY c on c.Z_PK = t.ZCATEGORY
       join ZUSAGEBLOCK b on b.Z_PK = c.ZBLOCK left join ZUSAGE u on u.Z_PK = b.ZUSAGE order by 1 desc""",
    [("Hour", "t:apple"), "App or site", "Seconds", "Device"], search=False)
sql("mail_messages", "Communication", "Mail messages", "Mail headers and previews. Backups leave mail out." + FFS, "*/Library/Mail/Envelope Index",
    """select m.date_received, m.date_sent, a.address, s.subject, b.url, m.read, m.flagged, m.deleted, y.summary from messages m left join addresses a on a.ROWID = m.sender
       left join subjects s on s.ROWID = m.subject left join mailboxes b on b.ROWID = m.mailbox left join summaries y on y.ROWID = m.summary order by 1 desc""",
    [("Received", "t:unix"), ("Sent", "t:unix"), "From", "Subject", "Mailbox", ("Read", "yes"), ("Flagged", "yes"), ("Deleted", "yes"), "Preview"], timeline="Mail")
@artifact("text_shortcuts", "Accounts & settings", "Text replacements", "Your own keyboard shortcuts.", [("Changed", "t:apple"), "Shortcut", "Phrase"])
def text_shortcuts(src):
    for f in src.files("*/TextReplacements.db", "*/UserDictionary.sqlite", "*/Keyboard/CoreDataUbiquitySupport/*.sqlite"):
        for t in ("ZTEXTREPLACEMENTENTRY", "ZUSERDICTIONARYENTRY"):
            yield from src.query(f, f"select ZTIMESTAMP, ZSHORTCUT, ZPHRASE from {t}")


@artifact("keyboard_words", "App activity", "Words the keyboard learned", "Words typed on older iOS versions, in the order they were stored.", ["Language file", "Word"])
def words(src):
    import re
    for f in src.files("*/Keyboard/*dynamic-text.dat"):
        for w in re.findall(rb"[\x21-\x7e\x80-\xff]{3,40}", src.read(f)):
            try:
                yield f.path.rsplit("/", 1)[-1], w.decode("utf-8")
            except UnicodeDecodeError:
                continue


@artifact("profiles", "Accounts & settings", "Configuration profiles", "Profiles installed on the phone, for example by a company, a school or an attacker.",
          [("Installed", "t:auto"), "Name", "Organization", "Identifier", "Description", "Contents"], timeline="Profile installed")
def profiles(src):
    for f in src.files("*ConfigurationProfiles/profile-*.stub"):
        d = src.plist(f)
        if isinstance(d, dict):
            yield (d.get("InstallDate"), d.get("PayloadDisplayName"), d.get("PayloadOrganization"), d.get("PayloadIdentifier"), d.get("PayloadDescription"),
                   [x.get("PayloadType") for x in d.get("PayloadContent") or [] if isinstance(x, dict)])


@artifact("device_name", "Device & system", "Device name", "The phone's name and region from the pairing service." + FFS, ["Setting", "Value"])
def device_name(src):
    for f in src.files("*data_ark.plist"):
        for k, v in (src.plist(f) or {}).items():
            if isinstance(v, (str, int, bool)):
                yield k.lstrip("-"), v


@artifact("dhcp", "Network & connections", "Network addresses", "Addresses the phone got from Wi-Fi routers." + FFS,
          [("Lease start", "t:auto"), "Network", "Phone's address", "Router", "Router hardware address", "Lease (s)"], timeline="Wi-Fi lease")
def dhcp(src):
    for f in src.files("*dhcpclient/leases/*.plist"):
        d = src.plist(f) or {}
        r = d.get("RouterHardwareAddress")
        yield d.get("LeaseStartDate"), d.get("SSID"), d.get("IPAddress"), d.get("RouterIPAddress"), r.hex(":") if isinstance(r, bytes) else r, d.get("LeaseLength")


sql("siri_contacts", "Contacts & calendar", "Contacts found by Siri", "Names, numbers and addresses iOS found in mail and messages, including people who aren't contacts." + FFS,
    "*/Library/Suggestions/entities.db", "select null, * from (select value, label from contactDetails union all select name, '' from contacts)",
    [("Time", "t:unix"), "Value", "Label"], search=True)
