"""Locate the external open-source tools this project drives."""
import shutil
import subprocess
import sys
from pathlib import Path

INSTALL_HINT = {
    "darwin": "brew install libimobiledevice ideviceinstaller",
    "linux": "sudo apt install libimobiledevice-utils ideviceinstaller usbmuxd",
}

TOOLS = [
    # name, purpose, required
    ("idevice_id", "list connected iOS devices", True),
    ("ideviceinfo", "read device information", True),
    ("idevicepair", "pair / trust the device", True),
    ("idevicebackup2", "create the full backup", True),
    ("idevicecrashreport", "copy crash & diagnostic logs", False),
    ("ideviceinstaller", "list installed apps live", False),
    ("idevicesyslog", "live system log", False),
    ("mvt-ios", "decrypt backup + spyware (IOC) scan", True),
    ("pymobiledevice3", "collect sysdiagnose (screen time, power log, shutdown log)", False),
]


def which(name: str) -> str | None:
    """Find a binary on PATH or next to the running Python (virtualenv bin/)."""
    found = shutil.which(name)
    if found:
        return found
    cand = Path(sys.executable).parent / name
    return str(cand) if cand.exists() else None


def version(path: str) -> str:
    for flag in ("--version", "-v"):
        try:
            r = subprocess.run([path, flag], capture_output=True, text=True, timeout=20)
            out = (r.stdout or r.stderr).strip().splitlines()
            for line in out:
                line = line.strip()
                if line and ("version" in line.lower() or line[0].isdigit() or " " in line):
                    return line[:80]
        except Exception:
            continue
    return ""


def check_all() -> list[dict]:
    plat = "darwin" if sys.platform == "darwin" else "linux"
    rows = []
    for name, purpose, required in TOOLS:
        path = which(name)
        hint = {"mvt-ios": "pip install mvt", "pymobiledevice3": "pip install pymobiledevice3"}.get(
            name, INSTALL_HINT.get(plat, ""))
        rows.append({"name": name, "purpose": purpose, "required": required,
                     "path": path, "ok": bool(path), "install": hint})
    return rows


def missing_required() -> list[str]:
    return [t["name"] for t in check_all() if t["required"] and not t["ok"]]
