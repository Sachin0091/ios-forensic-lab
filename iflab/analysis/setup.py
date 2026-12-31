"""First use, setup / restore history, iOS update history, app arrival dates, profiles."""
import plistlib
from collections import Counter
from datetime import datetime

from .common import Ctx

PURPLEBUDDY_KEYS = ["SetupState", "SetupVersion", "SetupLastExit", "RestoreChoice", "SetupFinishedAllSteps",
                    "GuessedCountry", "Language", "Locale", "PBDiagnostics4Shown", "CKStartupTime",
                    "lastPrepareLaunchSentinel", "SetupDone", "ForceNoBuddy"]


def _plain(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S UTC")
    if isinstance(v, bytes):
        return f"<{len(v)} bytes>"
    return v


def run(ctx: Ctx):
    # --- backup Info.plist / Status.plist
    for name in ("Info.plist", "Status.plist"):
        for base in (ctx.root, ctx.case.backup_dir):
            p = base / name if base else None
            if p and p.exists():
                try:
                    for k, v in plistlib.loads(p.read_bytes()).items():
                        if not isinstance(v, (dict, list, bytes)):
                            ctx.kv("backup", f"{name}:{k}", _plain(v))
                except Exception:
                    pass
                break

    # --- Setup assistant history
    p = ctx.path("HomeDomain", "Library/Preferences/com.apple.purplebuddy.plist")
    chronicle = []
    if p:
        try:
            pb = plistlib.loads(p.read_bytes())
            for k in PURPLEBUDDY_KEYS:
                if k in pb:
                    v = pb[k]
                    if k == "CKStartupTime":
                        v = ctx.local(v)[0] + " (local)"
                    ctx.kv("setup", k, _plain(v))
            for k, v in pb.items():
                if "chronicle" in k.lower() or "version" in k.lower() and isinstance(v, (str, list, dict)):
                    chronicle.append((k, v))
            ctx.kv("setup", "restored_from_backup", "yes" if pb.get("RestoreChoice") else "no / unknown")
        except Exception as e:
            ctx.log(f"   purplebuddy: {e}")
    if chronicle:
        ctx.kv("setup", "chronicle", {k: _plain(v) if not isinstance(v, (list, dict)) else str(v)[:800]
                                      for k, v in chronicle})

    # --- First use estimate: the day most app containers were created.
    firsts = [r[0][:10] for r in ctx.con.execute(
        "select first from domains where app not like 'iOS system%' and first != ''")]
    setup_day = ""
    if firsts:
        c = Counter(firsts)
        earliest = min(firsts)
        # Prefer the most common first-activity day; on a restored phone this is the restore day.
        setup_day, n = c.most_common(1)[0]
        if c[earliest] >= max(3, n // 3):
            setup_day = earliest
        ctx.kv("setup", "first_use_estimate", setup_day)
        ctx.kv("setup", "apps_created_that_day", c[setup_day])
        ctx.kv("setup", "oldest_file_in_backup", ctx.con.execute(
            "select min(ts) from files where ts != ''").fetchone()[0])

    # --- App arrival on this phone
    for b, first in ctx.con.execute("select bundle, first_seen from apps").fetchall():
        d = (first or "")[:10]
        if not d:
            arr = "no data in backup"
        elif setup_day and d == setup_day:
            arr = "restored / installed at setup"
        elif setup_day and d < setup_day:
            arr = "data restored from an older device"
        else:
            arr = "installed after setup"
        ctx.con.execute("update apps set arrival=? where bundle=?", (arr, b))

    # --- Configuration profiles / MDM
    stubs = ctx.find("%ConfigurationProfiles/profile-%")
    ctx.kv("setup", "configuration_profiles", len(stubs))
    mdm = ctx.find("%ConfigurationProfiles/CloudConfigurationDetails.plist")
    if mdm:
        try:
            cc = plistlib.loads(mdm[0][2].read_bytes())
            ctx.kv("setup", "supervised_or_mdm", "yes" if cc.get("IsSupervised") or cc.get("IsMDMUnremovable")
                   or cc.get("ConfigurationURL") else "no")
        except Exception:
            pass
    ctx.kv("setup", "reset_counter", "iOS does not record how many times a device was erased. Use the "
                                    "first-use date and gaps in the data instead.")
