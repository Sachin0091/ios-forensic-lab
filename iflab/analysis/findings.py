"""Turn the parsed data into security findings (critical / warning / info / good)."""
from .common import Ctx

JAILBREAK = ["cydia", "sileo", "zebra", "checkra1n", "palera1n", "unc0ver", "taurine", "odyssey",
             "dopamine", "chimera", "electra", "substrate", "trollstore", "filza"]
SENSITIVE = ["Microphone", "Camera", "Contacts", "Photos"]


def run(ctx: Ctx):
    con = ctx.con
    add = lambda sev, title, detail, module: con.execute(
        "insert into findings values (?,?,?,?)", (sev, title, detail, module))

    def kv(section, key, default=""):
        r = con.execute("select value from kv where section=? and key=?", (section, key)).fetchone()
        return r[0] if r else default

    # 1. Spyware indicators
    alerts = con.execute("select module, count(*) from alerts group by module").fetchall()
    ind = kv("scan", "indicators", "?")
    if alerts:
        for m, n in alerts:
            add("critical", f"Spyware indicator match in '{m}' ({n})",
                "mvt matched a known spyware/stalkerware indicator. Review Security > Alerts, keep the evidence "
                "and get expert help (e.g. Amnesty Security Lab / Access Now helpline).", "mvt")
    elif (ctx.mvt / "info.json").exists():
        add("good", "No known spyware indicators found",
            f"mvt checked the backup against {ind} published indicators (Pegasus, Predator, stalkerware...).", "mvt")
    else:
        add("warning", "Spyware scan did not run", "Run the analysis again with mvt installed.", "mvt")

    # 2. Jailbreak artefacts
    hits = set()
    for word in JAILBREAK:
        for (app,) in con.execute("select distinct app from files where lower(domain) like ? limit 3",
                                  (f"%{word}%",)):
            hits.add(app)
    if hits:
        add("critical", "Jailbreak-related apps or files", ", ".join(sorted(hits)), "files")

    # 3. Apps not from the App Store
    side = con.execute("select name from apps where store like 'Not from%'").fetchall()
    if side:
        add("warning", f"{len(side)} app(s) not installed from the App Store",
            ", ".join(r[0] for r in side) + " - could be TestFlight, enterprise or sideloaded. Verify you installed them.",
            "apps")

    # 4. Configuration profiles / MDM
    prof = int(kv("setup", "configuration_profiles", "0") or 0)
    if prof:
        add("warning", f"{prof} configuration profile(s) installed",
            "Profiles can install root certificates, VPNs or MDM control. Check Settings > General > VPN & Device "
            "Management and remove any you don't recognise.", "setup")
    if kv("setup", "supervised_or_mdm") == "yes":
        add("warning", "Device is supervised / MDM-managed", "An organisation can manage this phone.", "setup")

    # 5. Permissions
    for svc in SENSITIVE:
        apps = [r[0] for r in con.execute(
            "select distinct app from permissions where service=? and allowed=1 order by app", (svc,))]
        if apps:
            add("info", f"{len(apps)} apps can use the {svc}", ", ".join(apps), "permissions")
    loc = con.execute("select count(*) from location_clients where system=0").fetchone()[0]
    if loc:
        add("info", f"{loc} apps registered with Location Services",
            "See Permissions & Location for the list.", "permissions")

    # 6. Backup encryption
    enc = kv("backup", "Manifest.plist:IsEncrypted") or kv("device_live", "com.apple.mobile.backup:WillEncrypt")
    if str(enc).lower() in ("false", "0"):
        add("warning", "Backup was not encrypted",
            "Unencrypted backups omit Health, call history, Wi-Fi and Keychain data. Enable encryption.", "backup")

    # 7. Crash anomalies
    for proc, n in con.execute("select process, count(*) c from crashes group by process having c >= 10 "
                               "order by c desc limit 5"):
        add("info", f"{proc}: {n} crash/diagnostic reports",
            "Frequent reports are usually bugs, but repeated crashes of system services can be worth a look.",
            "logs")

    # 8. Reset / first use
    fu = kv("setup", "first_use_estimate")
    if fu:
        restored = kv("setup", "restored_from_backup")
        add("info", f"Phone first used on {fu}",
            f"Restored from a backup: {restored}. iOS keeps no reset counter.", "setup")
