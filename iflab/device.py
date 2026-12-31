"""Talk to a USB-connected iPhone/iPad through libimobiledevice (read-only operations)."""
import plistlib
import subprocess
import time

from .tools import which

# A few common identifiers -> marketing names (unknown ones show the raw identifier).
MODEL_NAMES = {
    "iPhone14,2": "iPhone 13 Pro", "iPhone14,3": "iPhone 13 Pro Max", "iPhone14,5": "iPhone 13",
    "iPhone14,7": "iPhone 14", "iPhone15,2": "iPhone 14 Pro", "iPhone15,3": "iPhone 14 Pro Max",
    "iPhone15,4": "iPhone 15", "iPhone15,5": "iPhone 15 Plus", "iPhone16,1": "iPhone 15 Pro",
    "iPhone16,2": "iPhone 15 Pro Max", "iPhone17,1": "iPhone 16 Pro", "iPhone17,2": "iPhone 16 Pro Max",
    "iPhone17,3": "iPhone 16", "iPhone17,4": "iPhone 16 Plus", "iPhone17,5": "iPhone 16e",
}


class DeviceError(RuntimeError):
    pass


def _run(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    exe = which(args[0])
    if not exe:
        raise DeviceError(f"{args[0]} not found - install libimobiledevice (see System page)")
    return subprocess.run([exe] + args[1:], capture_output=True, timeout=timeout)


def list_udids() -> list[str]:
    r = _run(["idevice_id", "-l"])
    return [ln.strip() for ln in r.stdout.decode(errors="replace").splitlines() if ln.strip()]


def pair_status(udid: str) -> tuple[bool, str]:
    r = _run(["idevicepair", "-u", udid, "validate"])
    msg = (r.stdout + r.stderr).decode(errors="replace").strip()
    return r.returncode == 0, msg


def pair(udid: str) -> tuple[bool, str]:
    """Starts pairing; the user must tap 'Trust' and enter the passcode on the phone."""
    r = _run(["idevicepair", "-u", udid, "pair"], timeout=90)
    msg = (r.stdout + r.stderr).decode(errors="replace").strip()
    return r.returncode == 0, msg


def info(udid: str, domain: str | None = None) -> dict:
    args = ["ideviceinfo", "-u", udid, "-x"]
    if domain:
        args += ["-q", domain]
    r = _run(args)
    if r.returncode != 0 or not r.stdout:
        raise DeviceError((r.stderr or r.stdout).decode(errors="replace").strip() or "ideviceinfo failed")
    return plistlib.loads(r.stdout)


def backup_encrypted(udid: str) -> bool | None:
    try:
        return bool(info(udid, "com.apple.mobile.backup").get("WillEncrypt"))
    except DeviceError:
        return None


def summary(udid: str) -> dict:
    """Everything the GUI needs to show a device card. Never raises."""
    d = {"udid": udid, "paired": False, "pair_msg": "", "error": ""}
    try:
        d["paired"], d["pair_msg"] = pair_status(udid)
        if not d["paired"]:
            return d
        i = info(udid)
        pt = i.get("ProductType", "")
        d.update({
            "name": i.get("DeviceName"), "model": MODEL_NAMES.get(pt, pt), "product_type": pt,
            "model_number": i.get("ModelNumber"), "ios": i.get("ProductVersion"),
            "build": i.get("BuildVersion"), "serial": i.get("SerialNumber"),
            "timezone": i.get("TimeZone"), "passcode_set": i.get("PasswordProtected"),
            "activation": i.get("ActivationState"), "class": i.get("DeviceClass"),
            "encrypted_backup": backup_encrypted(udid),
        })
        try:
            disk = info(udid, "com.apple.disk_usage")
            d["capacity_gb"] = round(disk.get("TotalDataCapacity", 0) / 1e9, 1)
            d["free_gb"] = round(disk.get("TotalDataAvailable", 0) / 1e9, 1)
        except DeviceError:
            pass
        try:
            bat = info(udid, "com.apple.mobile.battery")
            d["battery"] = bat.get("BatteryCurrentCapacity")
            d["charging"] = bat.get("BatteryIsCharging")
        except DeviceError:
            pass
    except Exception as e:  # surface any problem as text on the card
        d["error"] = str(e)
    return d


_cache: dict[str, tuple[float, dict]] = {}


def _summary_cached(udid: str) -> dict:
    """The GUI polls every few seconds; a full summary takes six USB queries, so paired phones are re-read
    only every 15 s. Phones that are not trusted yet (or report an error) are always re-checked."""
    t, d = _cache.get(udid, (0.0, {}))
    if d.get("paired") and not d.get("error") and time.time() - t < 15:
        return d
    d = summary(udid)
    _cache[udid] = (time.time(), d)
    return d


def list_devices() -> list[dict]:
    try:
        udids = list_udids()
        for gone in _cache.keys() - set(udids):
            _cache.pop(gone, None)
        return [_summary_cached(u) for u in udids]
    except DeviceError as e:
        return [{"udid": "", "error": str(e)}]
