"""Device state, settings, permissions, networks, SIM, iCloud, app usage and Apple Watch."""
import datetime as dt
import json
import re

from . import decode
from .engine import artifact, sql

DEV, NET, ACC, APP = "Device & system", "Network & connections", "Accounts & settings", "App activity"
PREFS = "HomeDomain/Library/Preferences/"


def _get(d, *keys):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


# ------------------------------------------------------------------ device
@artifact("backup_info", DEV, "Backup and phone", "Facts about the phone and this backup.", ["Property", "Value"])
def backup_info(src):
    import plistlib
    for base in (src.ctx.case.backup_dir, src.ctx.root):
        for name in ("Info.plist", "Status.plist"):
            p = base / name if base else None
            if p and p.exists():
                try:
                    d = plistlib.loads(p.read_bytes())
                except Exception:
                    continue
                for k, v in d.items():
                    if k not in ("Applications", "Installed Applications", "iTunes Files", "iTunes Settings", "iBooks Data 2"):
                        yield k, decode.simplify(v)
        if base and (base / "Info.plist").exists():
            break


@artifact("installed_apps", APP, "Installed apps", "Apps on the phone with purchase details from the App Store.",
          [("Bought / downloaded", "t:auto"), "App", "Bundle id", "Version", "Developer", "Category", "Apple ID", "App Store id", "Rating", "Released"], timeline="")
def installed(src):
    import plistlib
    base = src.ctx.case.backup_dir or src.ctx.root
    p = next((b / "Info.plist" for b in (base, src.ctx.root) if b and (b / "Info.plist").exists()), None)
    if not p:
        return
    for bundle, a in (plistlib.loads(p.read_bytes()).get("Applications") or {}).items():
        m = decode.plist(a.get("iTunesMetadata") or b"") or {}
        dl = m.get("com.apple.iTunesStore.downloadInfo") or {}
        yield (dl.get("purchaseDate"), m.get("itemName") or src.app(bundle), bundle, m.get("bundleShortVersionString"), m.get("artistName"), m.get("genre"),
               _get(dl, "accountInfo", "AppleID"), m.get("itemId"), _get(m, "rating", "label"), (m.get("releaseDate") or "")[:10])


sql("ios_versions", DEV, "iOS versions started", "iOS builds this phone has started, from the iCloud Drive service.",
    "HomeDomain/Library/Application Support/CloudDocs/session/db/client.db", "select date, os, br from boot_history order by 1 desc",
    [("First start", "t:auto"), "iOS build", "Service version"], timeline="iOS update")


@artifact("home_screen", DEV, "Home Screen", "Apps, folders and widgets by page.", ["Page", "Position", "Kind", "App / folder", "Inside folder"])
def home_screen(src):
    def items(lst, page, folder=""):
        for i, x in enumerate(lst, 1):
            if isinstance(x, str):
                yield page, i, "App", src.app(x), folder
            elif isinstance(x, dict):
                if "iconLists" in x:
                    yield page, i, "Folder", x.get("displayName"), folder
                    for sub in x["iconLists"]:
                        yield from items(sub, page, x.get("displayName") or "folder")
                elif "elements" in x:
                    for e in x["elements"]:
                        yield page, i, "Widget", src.app(e.get("containerBundleIdentifier") or e.get("bundleIdentifier") or ""), e.get("widgetIdentifier") or folder
                else:
                    yield page, i, "Widget" if x.get("widgetIdentifier") or x.get("elementType") else "App", \
                        src.app(x.get("bundleIdentifier") or x.get("displayIdentifier") or ""), folder
    for f in src.files("HomeDomain/Library/SpringBoard/IconState.plist"):
        d = src.plist(f) or {}
        yield from items(d.get("buttonBar") or [], "Dock")
        for n, page in enumerate(d.get("iconLists") or [], 1):
            yield from items(page, f"Page {n}")
        for x in d.get("ignored") or []:
            yield "App Library only", None, "App", src.app(x), ""


@artifact("control_center", DEV, "Control Center", "Controls in Control Center.", ["Position", "Control"])
def control_center(src):
    for f in src.files("HomeDomain/Library/ControlCenter/ModuleConfiguration.plist"):
        for i, m in enumerate((src.plist(f) or {}).get("module-identifiers") or [], 1):
            yield i, m


sql("widgets", DEV, "Widgets added", "When widgets were added.", "HomeDomain/Library/chronod/chrono.sql",
    "select DateAdded, BundleIdentifier, WidgetIdentifier from WidgetMetadata order by 1 desc", [("Added", "t:auto"), "App", "Widget"], timeline="Widget added")


# ------------------------------------------------------------------ app activity
sql("app_usage", APP, "App Store usage events", "Launches, foreground time, installs and updates recorded for App Store suggestions.",
    ["*/AMDSQLite.db*", "HomeDomain/Library/Caches/com.apple.appstored/storeUser.db"],
    """select u.time, u.type, u.eventSubType, u.adamId, round(u.foregroundDuration / 1000.0, 1), u.appVersion, u.networkType, u.batteryUsage, u.platform, u.timeZoneOffset
       from AMDAppStoreUsageEvents u order by 1 desc""",
    [("Time", "t:auto"), "Event", "Detail", "App Store id", "Foreground (s)", "App version", "Network", "Battery", "Platform", "Time zone offset"], search=False)
sql("app_store_views", APP, "App Store browsing", "Pages, searches and buttons used in the App Store.", "*/AMDSQLite.db*",
    """select eventTimeMillis, eventType, pageType, tab, adamId, relatedType, relatedId, price, sourceSwoosh from AMDAppStoreAnalyticsData order by 1 desc""",
    [("Time", "t:auto"), "Event", "Page", "Tab", "App Store id", "Related type", "Related id", "Price", "Section"], search=False)


@artifact("time_in_app", APP, "Time in Instagram and Facebook", "Exact sessions measured by Meta apps.",
          [("Opened", "t:unix"), ("Closed", "t:unix"), "App", "Minutes", "Account id", "Start event", "End event"])
def time_in_app(src):
    for f in src.files("*/time_in_app_*.db"):
        acct = re.search(r"time_in_app_(\d+)", f.path)
        for a, b, x, y in src.query(f, "select start_walltime, end_walltime, start_event, end_event from intervals order by 1 desc"):
            yield a, b, src.app(f.app), round((b - a) / 60, 2) if a and b else None, acct[1] if acct else "", x, y


@artifact("app_snapshots", APP, "App switcher snapshots", "Screenshots iOS took when apps went to the background. The dates show use.",
          [("Taken", "t:auto"), ("Last used", "t:auto"), ("Expires", "t:auto"), "App", "Screen", "Size", "Orientation", "File"], timeline="App in background")
def snapshots(src):
    for f in src.files("HomeDomain/Library/FrontBoard/applicationState.db"):
        for app, blob in src.query(f, """select a.application_identifier, k.value from kvs k join application_identifier_tab a on a.id = k.application_identifier
                join key_tab t on t.id = k.key where t.key = 'XBApplicationSnapshotManifest'"""):
            d = decode.plist(blob)
            d = decode.plist(d) if isinstance(d, bytes) else d
            for g in ((d or {}).get("snapshots") or {}).values():
                for s in (g.get("snapshots") or []) if isinstance(g, dict) else []:
                    if isinstance(s, dict):
                        size = s.get("referenceSize")
                        yield (s.get("creationDate"), s.get("lastUsedDate"), s.get("expirationDate"), src.app(app), s.get("name") or s.get("launchInterfaceIdentifier"),
                               size, s.get("interfaceOrientation"), s.get("relativePath") or s.get("filename"))


@artifact("app_folders", "Files & cloud", "App folders", "Where each app keeps its data on the phone.", ["App", "Bundle id", "App folder", "Data folder"])
def app_folders(src):
    for f in src.files("HomeDomain/Library/FrontBoard/applicationState.db"):
        for app, blob in src.query(f, """select a.application_identifier, k.value from kvs k join application_identifier_tab a on a.id = k.application_identifier
                join key_tab t on t.id = k.key where t.key = 'compatibilityInfo'"""):
            d = decode.plist(blob)
            d = decode.plist(d) if isinstance(d, bytes) else d
            if isinstance(d, dict):
                yield src.app(d.get("bundleIdentifier") or app), d.get("bundleIdentifier") or app, d.get("bundlePath"), d.get("sandboxPath")


@artifact("app_launches", APP, "Last app launches", "The last launch date iOS keeps per app.", [("Last launch", "t:auto"), "App", "Bundle id", ("Stopped since", "yes")], timeline="App last launched")
def launches(src):
    killed = set()
    for f in src.files(PREFS + "com.apple.mt.killed.plist"):
        killed = set((src.plist(f) or {}).get("killed") or [])
    for f in src.files(PREFS + "com.apple.mt.lastLaunch.plist"):
        for b, v in ((src.plist(f) or {}).get("launches") or {}).items():
            yield v, src.app(b), b, b in killed


@artifact("notifications_pending", APP, "Scheduled notifications", "Notifications apps have planned for later.",
          [("Shown at", "t:auto"), ("Requested", "t:auto"), "App", "Title", "Text", "Repeats"], timeline="")
def pending(src):
    ids = {}
    for f in src.files("HomeDomain/Library/UserNotifications/Library.plist", "HomeDomain/Library/UserNotifications/*.plist"):
        if f.path.count("/") == 2:
            for k, v in decode.flatten(src.plist(f) or {}):
                if isinstance(v, str):
                    ids[v] = k
    for f in src.files("HomeDomain/Library/UserNotifications/*/PendingNotifications.plist", "HomeDomain/Library/UserNotifications/*/DeliveredNotifications.plist"):
        folder = f.path.split("/")[2]
        items = src.plist(f)
        for n in items if isinstance(items, list) else [items]:
            if isinstance(n, dict):
                c = n.get("AppNotificationContent") if isinstance(n.get("AppNotificationContent"), dict) else n
                yield (n.get("TriggerDate") or n.get("AppNotificationTriggerDate"), n.get("RequestDate") or n.get("AppNotificationCreationDate"),
                       src.app(ids.get(folder, folder)), n.get("AppNotificationTitle") or c.get("title"), n.get("AppNotificationMessage") or c.get("body"),
                       n.get("TriggerRepeats"))


SERVICES = {"AddressBook": "Contacts", "BluetoothAlways": "Bluetooth", "BluetoothPeripheral": "Bluetooth sharing", "FaceID": "Face ID", "Liverpool": "iCloud",
            "MediaLibrary": "Music and media", "PhotosAdd": "Photos, add only", "SpeechRecognition": "Speech recognition", "Ubiquity": "iCloud Drive",
            "UserTracking": "Tracking", "Willow": "Home", "WebKitIntelligentTrackingPrevention": "Cross-site tracking"}
sql("permissions", ACC, "App permissions", "Which apps may use the camera, microphone, photos and other data, and when that changed.",
    "HomeDomain/Library/TCC/TCC.db",
    "select last_modified, client, service, case coalesce(auth_value, case allowed when 1 then 2 else allowed end, -1) when 0 then 'Denied' when 1 then 'Unknown' when 2 then 'Allowed' when 3 then 'Limited' else auth_value end, "
    "case auth_reason when 2 then 'You chose' when 3 then 'Changed in Settings' when 4 then 'Set by system' else auth_reason end, last_reminded from access order by 1 desc",
    [("Changed", "t:unix"), "App", "Permission", "Access", "Reason", ("Last reminder", "t:unix")], timeline="Permission changed")


@artifact("location_apps", "Location", "Apps using location", "Apps and services known to Location Services, and when they last used it.",
          [("Last used", "t:apple"), ("Last stopped", "t:apple"), "App", "Access", "Precise", "System service"], timeline="Location used")
def location_apps(src):
    for f in src.files("RootDomain/Library/Caches/locationd/clients.plist"):
        for k, v in (src.plist(f) or {}).items():
            if isinstance(v, dict):
                b = v.get("BundleId") or v.get("BundlePath") or k
                start = max((x for n, x in v.items() if n.endswith("TimeStarted") and isinstance(x, (int, float))), default=None)
                stop = max((x for n, x in v.items() if n.endswith("TimeStopped") and isinstance(x, (int, float))), default=None)
                acc = {0: "Not decided", 1: "Never", 2: "While using", 3: "While using", 4: "Always"}.get(v.get("Authorization"), v.get("Authorization"))
                yield start, stop, src.app(b.rsplit("/", 1)[-1] if "/" in b else b), acc, v.get("CorrectiveCompensationEnabled"), "yes" if v.get("isSystemService") else ""


# ------------------------------------------------------------------ location hints
sql("places_learned", "Location", "Places from apps", "Places iOS extracted from messages, mail, web pages and other content.",
    "HomeDomain/Library/PersonalizationPortrait/PPSQLDatabase.db",
    """select s.seconds_from_1970, l.cll_latitude_degrees, l.cll_longitude_degrees, l.clp_name, l.clp_thoroughfare, l.clp_locality, l.clp_administrativeArea, l.clp_country,
       s.bundle_id, s.group_id, l.category from loc_records l left join sources s on s.id = l.source_id order by 1 desc""",
    [("Source time", "t:unix"), "Latitude", "Longitude", "Name", "Street", "City", "Region", "Country", "App", "Group", "Category"], timeline="Place in content")
sql("names_learned", "App activity", "Names and topics from apps", "People, organizations, products and topics iOS extracted from content you viewed or wrote.",
    "HomeDomain/Library/PersonalizationPortrait/PPSQLDatabase.db",
    """select s.seconds_from_1970, n.name, n.category, s.bundle_id, s.group_id, n.language, n.occurrences_in_source from ne_records n left join sources s on s.id = n.source_id order by 1 desc""",
    [("Source time", "t:unix"), "Name", "Category code", "App", "Group", "Language", "Times"])


@artifact("weather_places", "Location", "Weather cities", "Cities saved in Weather on the phone and watch.", [("Updated", "t:auto"), "City", "Country", "Latitude", "Longitude", "Time zone", "Device"], timeline="")
def weather(src):
    for f in src.files("*/group.com.apple.weather.plist"):
        d = src.plist(f) or {}
        for c in d.get("Cities") or []:
            yield d.get("LastUpdated"), c.get("Name"), c.get("Country"), c.get("Lat"), c.get("Lon"), c.get("TimeZone"), "Phone"
    for f in src.files("*com.apple.nanoweatherprefs*"):
        for k, v in decode.flatten(src.plist(f) or {}):
            if k.endswith("Name") and isinstance(v, str):
                yield f.mtime, v, "", None, None, "", "Watch"


# ------------------------------------------------------------------ networks
@artifact("wifi_known", NET, "Wi-Fi networks", "Known networks with every date iOS keeps.",
          [("Added", "t:auto"), ("Joined by you", "t:auto"), ("Joined automatically", "t:auto"), ("Last seen", "t:auto"), ("Changed", "t:auto"), "Network", "Security", ("Hidden", "yes"),
           ("Hotspot", "yes"), "Added because", "Last disconnect reason", "Access points", "Captive portal"], timeline="")
def wifi_known(src):
    for f in src.files("SystemPreferencesDomain/com.apple.wifi.known-networks.plist"):
        for k, v in (src.plist(f) or {}).items():
            if isinstance(v, dict):
                yield (v.get("AddedAt"), v.get("JoinedByUserAt"), v.get("JoinedBySystemAt"), v.get("LastDiscoveredAt"), v.get("UpdatedAt"), _ssid(v, k),
                       v.get("SupportedSecurityTypes"), v.get("Hidden"), v.get("PersonalHotspot"), v.get("AddReason"), v.get("LastDisconnectReason"),
                       len(v.get("BSSList") or []), _get(v, "CaptiveProfile", "CaptiveNetwork"))


def _ssid(v, k):
    s = v.get("SSID")
    return s.decode("utf-8", "replace") if isinstance(s, bytes) else s or k.split(".ssid.")[-1]


@artifact("wifi_points", "Location", "Wi-Fi access points", "Routers this phone connected to, with the location iOS saved for them.",
          [("Last connected", "t:auto"), "Network", "BSSID", "Channel", "Latitude", "Longitude", "Accuracy (m)", ("Location time", "t:auto")], timeline="Wi-Fi connected")
def wifi_points(src):
    for f in src.files("SystemPreferencesDomain/com.apple.wifi.known-networks.plist"):
        for k, v in (src.plist(f) or {}).items():
            for b in (v.get("BSSList") or []) if isinstance(v, dict) else []:
                loc = {**b, **(b.get("Location") if isinstance(b.get("Location"), dict) else {})}
                yield (b.get("LastAssociatedAt"), _ssid(v, k), b.get("BSSID"), b.get("Channel"), loc.get("LocationLatitude"), loc.get("LocationLongitude"),
                       loc.get("LocationAccuracy"), loc.get("LocationTimestamp"))


@artifact("wifi_private", NET, "Private Wi-Fi addresses", "The random address this phone showed to each network. Useful to match router logs.",
          [("Added", "t:auto"), ("Address made", "t:auto"), ("Link lost", "t:auto"), "Network", "BSSID", "Address used", ("First join with it", "t:auto")], timeline="")
def wifi_private(src):
    for f in src.files("*com.apple.wifi-private-mac-networks.plist"):
        for k, lst in (src.plist(f) or {}).items():
            for v in lst if isinstance(lst, list) else []:
                m = v.get("PRIVATE_MAC_ADDRESS")
                m = next((x for x in m.values() if isinstance(x, bytes)), None) if isinstance(m, dict) else m
                yield (v.get("addedAt"), v.get("lastJoined") or v.get("MacGenerationTimeStamp"), v.get("LinkDownTimestamp"), v.get("SSID_STR") or _ssid(v, ""), v.get("BSSID"),
                       ":".join(f"{x:02x}" for x in m) if isinstance(m, bytes) else m, v.get("FirstJoinWithNewMacTimestamp"))


@artifact("bluetooth_devices", NET, "Bluetooth devices", "Paired and nearby Bluetooth devices.",
          [("Last seen", "t:auto"), ("Last connected", "t:auto"), "Name", "Address", "Kind", "Default name", "Details"], timeline="")
def bluetooth(src):
    for f in src.files("*com.apple.MobileBluetooth.devices.plist"):
        for addr, v in (src.plist(f) or {}).items():
            if isinstance(v, dict):
                yield (v.get("LastSeenTime"), None, v.get("Name"), addr, "Paired", v.get("DefaultName"),
                       {k: x for k, x in v.items() if k in ("DeviceIdProduct", "DeviceIdVendor", "UserNameKey", "CarPlayType", "SerialNumber")})
    for f in src.files("*com.apple.MobileBluetooth.ledevices.paired.db", "*com.apple.MobileBluetooth.ledevices.other.db"):
        t = "PairedDevices" if "paired" in f.path else "OtherDevices"
        for r in src.query(f, f"select LastSeenTime, LastConnectionTime, Name, coalesce(ResolvedAddress, Address), Uuid from {t}"):
            yield r[0], r[1], r[2], r[3], "Paired (LE)" if "paired" in f.path else "Seen nearby (LE)", "", {"uuid": r[4], "last seen as stored": r[0]}


sql("data_usage", NET, "Data used by apps", "Mobile and Wi-Fi traffic per app and process.", "WirelessDomain/Library/Databases/DataUsage.sqlite",
    """select u.ZTIMESTAMP, p.ZFIRSTTIMESTAMP, p.ZTIMESTAMP, coalesce(p.ZBUNDLENAME, p.ZPROCNAME), case when instr(p.ZPROCNAME, '/') > 8 and length(p.ZPROCNAME) > 36 and substr(p.ZPROCNAME, 9, 1) = '-' then substr(p.ZPROCNAME, instr(p.ZPROCNAME, '/') + 1) else p.ZPROCNAME end, round(u.ZWWANIN / 1e6, 3), round(u.ZWWANOUT / 1e6, 3),
       round(u.ZWIFIIN / 1e6, 3), round(u.ZWIFIOUT / 1e6, 3) from ZLIVEUSAGE u left join ZPROCESS p on p.Z_PK = u.ZHASPROCESS order by 1 desc""",
    [("Recorded", "t:apple"), ("Process first used", "t:apple"), ("Process last used", "t:apple"), "App", "Process", "Mobile in (MB)", "Mobile out (MB)", "Wi-Fi in (MB)",
     "Wi-Fi out (MB)"], search=False)
sql("data_processes", NET, "Processes that used the network", "Every process that ever used data, including removed apps.", "WirelessDomain/Library/Databases/DataUsage.sqlite",
    "select ZTIMESTAMP, ZFIRSTTIMESTAMP, ZBUNDLENAME, ZPROCNAME from ZPROCESS order by 1 desc", [("Last used", "t:apple"), ("First used", "t:apple"), "App", "Process"])


@artifact("data_daily", NET, "Network baseline by process", "Traffic totals per process kept by iOS analytics.",
          [("Date", "t:auto"), "Process", "Wi-Fi in", "Wi-Fi out", "Mobile in", "Mobile out"], search=False)
def data_daily(src):
    for f in src.files(PREFS + "com.apple.osanalytics.addaily.plist"):
        for p, v in ((src.plist(f) or {}).get("netUsageBaseline") or {}).items():
            if isinstance(v, list) and len(v) >= 5:
                yield v[0], p, *v[1:5]


@artifact("sim", NET, "SIM cards and numbers", "SIM and eSIM cards used in this phone.", [("Time", "t:auto"), "Slot / id", "Number", "Label", "Kind", "Details"], timeline="SIM")
def sim(src):
    for f in src.files("WirelessDomain/Library/Preferences/com.apple.commcenter.data.plist"):
        d = src.plist(f) or {}
        for k, v in (d.get("PersonalWallet") or {}).items():
            i = v.get("info") or {} if isinstance(v, dict) else {}
            yield i.get("ts"), k, i.get("mdn"), i.get("label-id"), i.get("type") or ("eSIM" if i.get("esim") else "SIM"), {a: b for a, b in i.items() if a not in ("mdn", "ts")}
        for k, v in (d.get("unique-sim-label-store") or {}).items():
            yield v.get("ts"), k, "", v.get("text"), "Label", v.get("tag")
    for f in src.files("WirelessDomain/Library/Databases/CellularUsage.db"):
        for r in src.query(f, "select last_update_time, subscriber_id, subscriber_mdn, slot_id from subscriber_info"):
            yield r[0], r[1], r[2], f"Slot {r[3]}", "Subscriber", ""


@artifact("cellular", NET, "Mobile network settings", "IMEI, carrier and SIM settings.", ["Setting", "Value"])
def cellular(src):
    for f in src.files("WirelessDomain/Library/Preferences/com.apple.commcenter.plist", "WirelessDomain/Library/Preferences/com.apple.commcenter.device_specific_nobackup.plist"):
        for k, v in decode.flatten(src.plist(f) or {}):
            if v not in (None, "", [], {}) and not re.search(r"entitlement", k, re.I):
                yield k, decode.simplify(v)


@artifact("network_config", NET, "VPN, filters and services", "VPNs, content filters and network services set up on the phone.", ["Name", "App", "Kind", "Details"])
def network_config(src):
    for f in src.files("SystemPreferencesDomain/com.apple.networkextension.plist"):
        for k, v in (src.plist(f) or {}).items():
            if isinstance(v, dict) and v.get("Name"):
                s = decode.simplify({a: b for a, b in v.items() if b not in (None, False, "", [], {}) and a not in ("Name", "Application")})
                kind = next((n for n in ("VPN", "AppVPN", "ContentFilter", "DNSProxy", "DNSSettings", "PathController", "Relay") if v.get(n)), "Configuration")
                yield v.get("Name"), src.app(v.get("Application") or ""), {"PathController": "Data rules", "ContentFilter": "Content filter"}.get(kind, kind), s
    for f in src.files("*SystemConfiguration/preferences.plist"):
        for k, v in ((src.plist(f) or {}).get("NetworkServices") or {}).items():
            yield v.get("UserDefinedName") or k, "", "Network service", v.get("Interface")


@artifact("carplay", DEV, "Cars and CarPlay", "Cars connected through CarPlay and apps used in them.", [("Time", "t:auto"), "Event", "Car / app", "Details"], timeline="CarPlay")
def carplay(src):
    for f in src.files(PREFS + "com.apple.internal.carkitd.plist"):
        for e in (src.plist(f) or {}).get("CARConnectionTimeEventStorage", []) or next((v for k, v in (src.plist(f) or {}).items() if k.startswith("CARConnectionTimeEvent")), []):
            p = e.get("payload")
            p = decode.plist(p) if isinstance(p, bytes) else p
            p = decode.simplify(p) if p else {}
            name = next((v for k, v in decode.flatten(p) if re.search(r"name|model", k, re.I) and isinstance(v, str)), "")
            yield e.get("timestamp"), e.get("event"), name, p
    for f in src.files(PREFS + "com.apple.CarPlayApp.plist"):
        for app, t in ((src.plist(f) or {}).get("CARRecentAppHistory") or {}).items():
            yield t, "App used in car", src.app(app), ""


# ------------------------------------------------------------------ accounts and settings
sql("accounts", ACC, "Accounts", "Accounts signed in on the phone.", "HomeDomain/Library/Accounts/Accounts3.sqlite",
    """select a.ZDATE, t.ZACCOUNTTYPEDESCRIPTION, a.ZUSERNAME, a.ZACCOUNTDESCRIPTION, a.ZOWNINGBUNDLEID, a.ZACTIVE, a.ZAUTHENTICATED, a.ZIDENTIFIER, t.ZIDENTIFIER
       from ZACCOUNT a left join ZACCOUNTTYPE t on t.Z_PK = a.ZACCOUNTTYPE order by 1 desc""",
    [("Added", "t:apple"), "Type", "User name", "Description", "App", ("Active", "yes"), ("Signed in", "yes"), "Identifier", "Type id"], timeline="")


@artifact("restrictions", ACC, "Security settings and limits", "Passcode, Screen Time and management rules in effect.", ["Setting", "Value", "Kind"])
def restrictions(src):
    for f in src.files("*ConfigurationProfiles/UserSettings.plist"):
        d = src.plist(f) or {}
        for kind, label in (("restrictedBool", "Allowed"), ("restrictedValue", "Limit"), ("assignedObject", "Assigned")):
            for k, v in (d.get(kind) or {}).items():
                yield k, v.get("value") if isinstance(v, dict) and "value" in v else v, label
    for f in src.files("*CloudConfigurationDetails.plist"):
        for k, v in (src.plist(f) or {}).items():
            yield k, v, "Device management"


@artifact("setting_changes", ACC, "Security setting changes", "When security and restriction settings changed, and which process changed them.",
          [("Time", "t:auto"), "Setting", "Event", "Process", "Kind"], timeline="Setting changed")
def setting_changes(src):
    def walk(d, path):
        if isinstance(d, dict):
            t = next((v for v in d.values() if isinstance(v, dt.datetime)), None)
            if t:
                yield t, path[-1] if path else "", d.get("event") or d.get("Event"), d.get("process") or d.get("Process"), " > ".join(path[:-1])
            for k, v in d.items():
                yield from walk(v, path + [str(k)])
        elif isinstance(d, list):
            for x in d:
                yield from walk(x, path)
    for f in src.files("*MCSettingsEvents.plist"):
        yield from walk(src.plist(f) or {}, [])


@artifact("focus", ACC, "Focus modes", "Focus modes and when they were turned on.", [("Time", "t:apple"), "Mode", "What", "By", "Details"], timeline="Focus")
def focus(src):
    names = {}
    for f in src.files("HomeDomain/Library/DoNotDisturb/DB/ModeConfigurations.json"):
        for store in (src.json(f) or {}).get("data", []):
            for mid, m in (store.get("modeConfigurations") or {}).items():
                mode = m.get("mode") or {}
                names[mid] = mode.get("name", mid)
                yield m.get("created"), names[mid], "Set up", "", m.get("triggers")
    for f in src.files("HomeDomain/Library/DoNotDisturb/DB/Assertions.json"):
        for store in (src.json(f) or {}).get("data", []):
            for rec in store.get("storeAssertionRecords") or []:
                a = rec.get("assertionDetails") or {}
                mid = a.get("assertionDetailsModeIdentifier", "")
                yield rec.get("assertionStartDateTimestamp"), names.get(mid, mid), "Turned on", _get(rec, "assertionSource", "assertionClientIdentifier"), a
            for rec in store.get("storeInvalidationRecords") or []:
                x = rec.get("invalidationAssertion") or {}
                mid = _get(x, "assertionDetails", "assertionDetailsModeIdentifier") or ""
                yield rec.get("invalidationDateTimestamp"), names.get(mid, mid), "Turned off", _get(rec, "invalidationSource", "assertionClientIdentifier"), rec.get("invalidationReason")


sql("alarms", DEV, "Alarms", "Alarms with the last time each rang or was snoozed.", "*mobiletimerd/Library/local.sqlite",
    """select ZLASTMODIFIEDDATE, ZFIREDDATE, ZDISMISSEDDATE, ZSNOOZEFIREDATE, printf('%02d:%02d', ZHOUR, ZMINUTE), ZTITLE, ZENABLED, ZREPEATSCHEDULE, ZSLEEPALARM
       from ZMTCDALARM order by 1 desc""",
    [("Changed", "t:apple"), ("Last rang", "t:apple"), ("Dismissed", "t:apple"), ("Snoozed until", "t:apple"), "Time", "Label", ("On", "yes"), "Repeat code", ("Sleep alarm", "yes")])
sql("timers", DEV, "Timers", "Timers set in Clock.", "*mobiletimerd/Library/local.sqlite",
    "select ZLASTMODIFIEDDATE, ZFIREDDATE, ZDURATION, ZTITLE, ZSTATE from ZMTCDTIMER order by 1 desc",
    [("Changed", "t:apple"), ("Last rang", "t:apple"), "Seconds", "Label", "State"])


@artifact("world_clock", DEV, "World clock", "Cities in the world clock.", ["City", "Country", "Time zone", "Latitude", "Longitude"])
def world_clock(src):
    for f in src.files(PREFS + "com.apple.mobiletimer.plist"):
        for c in (src.plist(f) or {}).get("cities") or []:
            x = c.get("city") or {}
            x = x if isinstance(x, dict) else {"name": x}
            yield (x.get("name") or x.get("unlocalizedName") or x.get("identifier"), x.get("countryName") or x.get("unlocalizedCountryName"), x.get("timeZone"),
                   x.get("latitude"), x.get("longitude"))


@artifact("keyboard_contexts", APP, "Keyboard languages by chat", "Chats and fields where a keyboard was used, from any app.", ["App", "Chat or field", "Keyboard"])
def keyboard_contexts(src):
    for f in src.files("*/Library/Preferences/UITextInputContextIdentifiers.plist"):
        for k, v in (src.plist(f) or {}).items():
            yield src.app(f.app), k, v


sql("keyboard_stats", APP, "Typing statistics", "Counts kept by the keyboard.", "KeyboardDomain/Library/Keyboard/user_model_database.sqlite",
    "select last_update_date, creation_date, key, coalesce(value, value_integer, value_real, value_text) from usermodeldurablerecords order by 1 desc",
    [("Updated", "t:auto"), ("Created", "t:auto"), "Measure", "Value"])


@artifact("emoji", APP, "Emoji used", "Recent emoji and how often each was used.", ["Rank", "Emoji", "Uses recorded"])
def emoji(src):
    for f in src.files(PREFS + "com.apple.EmojiPreferences.plist"):
        d = (src.plist(f) or {}).get("EMFDefaultsKey") or {}
        use = d.get("EMFUsageHistoryKey") or {}
        rec = d.get("EMFRecentsKey") or []
        for i, e in enumerate(rec, 1):
            yield i, e, len(use[e]) if isinstance(use.get(e), list) else use.get(e)
        for e, n in use.items():
            if e not in rec:
                yield None, e, len(n) if isinstance(n, list) else n


@artifact("backup_history", DEV, "Backup settings and errors", "iCloud and computer backup settings, dates and failed attempts.", [("Time", "t:auto"), "Setting", "Value"], timeline="")
def backup_history(src):
    for f in src.files(PREFS + "com.apple.mobile.ldbackup.plist", PREFS + "com.apple.MobileBackup.plist"):
        d = src.plist(f) or {}
        for k, v in d.items():
            if k == "BackupStateInfo" and isinstance(v, dict):
                yield v.get("date"), "Last iCloud backup attempt", {a: b for a, b in v.items() if a in ("state", "progress", "isBackground")}
                for e in v.get("errors") or []:
                    yield e.get("date"), "Backup error", e.get("localizedDescription") or e.get("code")
            elif k == "LastiTunesBackupDate":
                yield (v + 978307200 if isinstance(v, (int, float)) else v), "Last backup to a computer", ""
            else:
                yield v if isinstance(v, dt.datetime) else None, k, "" if isinstance(v, dt.datetime) else v


@artifact("find_my", ACC, "Find My settings", "Find My status on this phone.", ["Setting", "Value"])
def find_my(src):
    for f in src.files("*com.apple.icloud.findmydeviced.FMIPAccounts.plist"):
        for k, v in decode.flatten(src.plist(f) or {}):
            yield k, v


@artifact("sound", DEV, "Sound settings", "Volume per output, and silent mode.", ["Setting", "Value", "Device"])
def sound(src):
    for f in src.files("*com.apple.mediaexperience*"):
        for k, v in decode.flatten(src.plist(f) or {}):
            yield k, v, "Watch" if "Nano" in f.path or "DeviceRegistry" in f.path else "Phone"


@artifact("voice_training", DEV, "Siri voice training", "Recordings used to teach Siri your voice.", [("Recorded", "t:auto"), "File", "Details"], timeline="")
def voice(src):
    for f in src.files("*/VoiceTrigger/SAT/*/audio/*.json"):
        d = src.json(f) or {}
        yield d.get("grainedDate"), f.path.rsplit("/", 1)[-1], d


@artifact("app_settings", ACC, "All settings files", "Every value in every preferences file of iOS and all apps. Search here for anything without its own table.",
          ["App", "File", "Setting", "Value", ("Date value", "t:auto")])
def app_settings(src):
    skip = re.compile(r"^(NS|Apple|AK|PK|com\.apple\.gms|INNext|WebKit)")
    for f in src.files("*/Library/Preferences/*.plist", "*/Preferences/*.plist"):
        d = src.plist(f)
        if not isinstance(d, dict):
            continue
        app, name, n = src.app(f.app), f.path.rsplit("/", 1)[-1], 0
        for k, v in decode.flatten(decode.simplify(d) if not any(isinstance(x, dt.datetime) for x in d.values()) else d):
            if v in (None, "", [], {}) or (skip.match(k) and f.app.startswith("iOS")):
                continue
            n += 1
            if n > 3000:
                src.notes.append(f"{name}: first 3,000 values")
                break
            s = decode.simplify(v)
            s = json.dumps(s, ensure_ascii=False, default=str) if isinstance(s, (dict, list)) else s
            yield app, name, k[:300], s[:2000] if isinstance(s, str) else s, v if isinstance(v, dt.datetime) else None


# ------------------------------------------------------------------ iCloud, shortcuts, wallet
CD = "HomeDomain/Library/Application Support/CloudDocs/session/db/"


@artifact("icloud_files", "Files & cloud", "iCloud Drive files", "Files and folders in iCloud Drive, including those not on this phone.",
          [("Created", "t:unix"), ("Changed", "t:unix"), ("Last opened", "t:unix"), "Name", "Folder", "Bytes", "Kind", ("In trash", "yes"), "Listed by"])
def icloud_files(src):
    for name, table in (("client.db", "client_items"), ("server.db", "server_items")):
        for f in src.files(CD + name):
            rows = list(src.query(f, f"""select item_id, item_parent_id, item_birthtime, version_mtime, item_lastusedtime, coalesce(item_filename, version_name),
                                         version_size, item_type, item_trash_put_back_path from {table}"""))
            up = {r[0]: (r[1], r[5]) for r in rows}
            for r in rows:
                path, p, hops = [], r[1], 0
                while p in up and hops < 30:
                    path.append(up[p][1] or "")
                    p, hops = up[p][0], hops + 1
                yield (r[2], r[3], r[4], r[5], "/".join(reversed([x for x in path if x])), r[6], {0: "Folder", 1: "File", 2: "Package", 3: "Alias"}.get(r[7], r[7]),
                       bool(r[8]), "This phone" if name == "client.db" else "iCloud")


sql("icloud_devices", "Files & cloud", "Devices on this iCloud account", "Names of devices that changed files in iCloud Drive.", CD + "server.db", "select key, name from devices",
    ["Number", "Device name"])
sql("icloud_apps", "Files & cloud", "Apps using iCloud Drive", "Apps with iCloud folders, including removed apps.", CD + "client.db", "select app_library_name from app_libraries order by 1", ["App folder"])

SC = "HomeDomain/Library/Shortcuts/Shortcuts.sqlite"
sql("shortcuts", APP, "Shortcuts", "Shortcuts and automations on the phone.", SC,
    """select ZCREATIONDATE, ZMODIFICATIONDATE, ZLASTRUNEVENTDATE, ZNAME, ZACTIONCOUNT, ZRUNEVENTSCOUNT, ZSOURCE, ZLASTSAVEDONDEVICENAME, ZTOMBSTONED from ZSHORTCUT""",
    [("Created", "t:apple"), ("Changed", "t:apple"), ("Last run", "t:apple"), "Name", "Actions", "Runs", "Source", "Saved on", ("Deleted", "yes")])
sql("shortcut_runs", APP, "Shortcut runs", "Every recorded run of a shortcut.", SC,
    "select e.ZDATE, s.ZNAME, e.ZSOURCE, e.ZOUTCOME from ZSHORTCUTRUNEVENT e left join ZSHORTCUT s on s.Z_PK = e.ZSHORTCUT order by 1 desc",
    [("Time", "t:apple"), "Shortcut", "Started by", "Outcome code"], timeline="Shortcut run")


@artifact("shortcut_actions", APP, "Shortcut steps", "What each shortcut does.", ["Shortcut", "Step", "Action", "Parameters"])
def shortcut_actions(src):
    for f in src.files(SC):
        for name, blob in src.query(f, "select s.ZNAME, a.ZDATA from ZSHORTCUTACTIONS a left join ZSHORTCUT s on s.Z_PK = a.ZSHORTCUT"):
            for i, a in enumerate(decode.plist(blob or b"") or [], 1):
                if isinstance(a, dict):
                    yield name, i, a.get("WFWorkflowActionIdentifier"), a.get("WFWorkflowActionParameters")


@artifact("automations", APP, "Automations", "What starts each automation.", ["Shortcut", "Trigger", "Details", ("On", "yes")])
def automations(src):
    for f in src.files(SC):
        for t in ("ZUNIFIEDTRIGGER", "ZTRIGGER"):
            for name, blob, on in src.query(f, f"select s.ZNAME, u.ZDATA, coalesce(u.ZENABLEMENT, u.ZENABLED) from {t} u left join ZSHORTCUT s on s.Z_PK = u.ZSHORTCUT"):
                d = decode.simplify(decode.plist(blob or b"") or {})
                yield name, d.get("WFTriggerIdentifier") if isinstance(d, dict) else "", d, on


@artifact("wallet", ACC, "Wallet passes", "Passes, tickets and cards in Wallet.", [("Added", "t:auto"), "Organization", "Description", "Type", "Relevant date", "Fields"], timeline="")
def wallet(src):
    for f in src.files("*.pkpass/pass.json"):
        d = src.json(f)
        if d is None:
            try:
                d = json.loads(src.read(f).decode("utf-16"))
            except (ValueError, UnicodeDecodeError):
                continue
        kind = next((k for k in ("boardingPass", "eventTicket", "coupon", "storeCard", "generic", "paymentPass") if k in d), "payment card" if "paymentCard" in d else "")
        fields = {x.get("label") or x.get("key"): x.get("value") for part in (d.get(kind) or {}).values() if isinstance(part, list) for x in part if isinstance(x, dict)}
        yield f.mtime, d.get("organizationName"), d.get("description"), kind, d.get("relevantDate"), fields
    for f in src.files("*nanopasses.sqlite3"):
        for r in src.query(f, "select ingested_date, organization_name, localized_description, type_id from pass"):
            yield r[0] + 978307200 if isinstance(r[0], (int, float)) and r[0] < 9.6e8 else r[0], r[1], r[2], f"On watch: {r[3]}", "", ""


# ------------------------------------------------------------------ Apple Watch
W = "Apple Watch"
NM = "HomeDomain/Library/DeviceRegistry/*/NanoMail/registry.sqlite"
sql("watch_mail", W, "Mail on the watch", "Messages synced to the watch's Mail app.", NM,
    "select m.DATE_RECEIVED, coalesce(b.CUSTOM_NAME, b.URL), m.CONVERSATION_ID, m.STATUS, m.CONTENT_SYNCED, m.ID from SYNCED_MESSAGE m left join MAILBOX b on b.ID = m.MAILBOX_ID order by 1 desc",
    [("Received", "t:auto"), "Mailbox", "Conversation", "Status code", ("Content synced", "yes"), "Message id"], timeline="Mail on watch")
sql("watch_mail_accounts", W, "Mail accounts on the watch", "", NM, "select DISPLAY_NAME, EMAIL_ADDRESSES, USERNAME, TYPE_IDENTIFIER from SYNCED_ACCOUNT",
    ["Account", "Addresses", "User name", "Type"])


@artifact("watch_devices", W, "Paired watches", "Watches paired with this phone and every recorded change: name, model, watchOS version, serial number, last active date.",
          [("Recorded", "t:apple"), "Entry", "Property", "Value", ("Value as date", "t:apple"), "Watch id"], timeline="")
def watch(src):
    """history.plist holds one protobuf message without a published schema. Layout as documented by iLEAPP's
    appleWatchRegistryHistory module: entry (2) > number 1, date 2, device 3 > id 1, change 2 > properties 2 > names 1, values 2."""
    import struct

    def secure_values():
        for f in src.files("HomeDomain/Library/DeviceRegistry.state/historySecureProperties.plist"):
            d = src.plist(f)
            for k, v in decode.flatten(d or {}):
                if isinstance(v, (str, int, float)):
                    yield k.rsplit(" > ", 1)[-1], v

    def typed(b):
        for n, w, v in decode.protobuf(b):
            if n == 1 and w == 2:
                return v.decode("utf-8", "replace"), None
            if n == 2 and w == 2:
                is_date = any(x == 10 for x, _, _ in decode.protobuf(b))
                for m, x, y in decode.protobuf(v):
                    if x == 1:
                        d = struct.unpack("<d", y)[0]
                        return (None, d) if is_date else (d, None)
                    if x == 5:
                        return round(struct.unpack("<f", y)[0], 4), None
                    if x == 0 and m in (1, 5):
                        return y, None
            if n == 3 and w == 2:
                u = decode.blob_text(v)
                return secure.get(u, u), None
            if n == 5 and w == 2:
                return " x ".join(str(struct.unpack("<f", y)[0]) for _, x, y in decode.protobuf(v) if x == 5), None
            return decode.blob_text(v) if isinstance(v, bytes) else v, None
        return None, None
    secure = {str(k): v for k, v in secure_values()}
    for f in src.files("HomeDomain/Library/DeviceRegistry.state/history.plist"):
        d = src.plist(f) or {}
        data = d.get("data") if isinstance(d, dict) else None
        src.use(f)
        for n, w, entry in decode.protobuf(data) if isinstance(data, bytes) else []:
            if n != 2 or w != 2:
                continue
            e = {k: v for k, _, v in reversed(decode.protobuf(entry))}
            dev = {k: v for k, _, v in reversed(decode.protobuf(e.get(3) or b""))}
            props = decode.protobuf(decode.pb_get(dev.get(2) or b"", 2, default=b""))
            names = [v.decode("utf-8", "replace") for k, _, v in props if k == 1]
            values = [v for k, _, v in props if k == 2]
            when = struct.unpack("<d", e[2])[0] if isinstance(e.get(2), bytes) and len(e[2]) == 8 else None
            for name, v in zip(names, values) if len(names) == len(values) else []:
                x, t = typed(decode.pb_get(v, 2, 1, default=b""))
                yield when, e.get(1), name, x, t, decode.blob_text(dev.get(1) or b"")
