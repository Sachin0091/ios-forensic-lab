"""Keychain decryption for encrypted iTunes/Finder backups.

keychain-backup.plist (KeychainDomain) holds arrays genp / inet / cert / keys. Each item's v_Data is
  uint32 version | uint32 protection class | uint32 len | wrapped key | AES-GCM ciphertext | 16-byte tag
The wrapped key is unwrapped (RFC 3394) with the class key from the backup keybag (which needs the
backup password). Version 3 items decrypt to a DER SET of (UTF8String key, value) pairs.
Classes 9-11 ("...ThisDeviceOnly") are wrapped with a hardware key and can never be read from a backup.

Results go to <case>/keychain.db. Secret values are stored only when the examiner asks for it.
"""
import hashlib
import plistlib
import sqlite3
import struct
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap

CLASSES = {6: "WhenUnlocked", 7: "AfterFirstUnlock", 8: "Always", 9: "WhenUnlockedThisDeviceOnly",
           10: "AfterFirstUnlockThisDeviceOnly", 11: "AlwaysThisDeviceOnly", 12: "WhenPasscodeSetThisDeviceOnly"}
KINDS = {"genp": "Generic password / token", "inet": "Internet password", "cert": "Certificate", "keys": "Key"}
SCHEMA = """CREATE TABLE IF NOT EXISTS keychain(kind TEXT, cls TEXT, agrp TEXT, service TEXT, account TEXT,
  label TEXT, server TEXT, protocol TEXT, created TEXT, modified TEXT, secret_len INT, secret_kind TEXT,
  secret TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS keychain_info(key TEXT PRIMARY KEY, value TEXT);"""


# ------------------------------------------------------------------ crypto
def gcm_decrypt_zero_iv(key: bytes, data: bytes) -> bytes:
    """Apple uses AES-GCM with an EMPTY IV here. For an empty IV, J0 = GHASH(0^128) = 0, so the payload is
    AES-CTR starting at counter 1. (The tag is not checked; a wrong key fails at DER parsing instead.)"""
    ct = data[:-16]
    d = Cipher(algorithms.AES(key), modes.CTR(b"\x00" * 15 + b"\x01")).decryptor()
    return d.update(ct) + d.finalize()


def decrypt_item(blob: bytes, class_keys: dict) -> tuple[dict | None, int, str]:
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 12:
        return None, 0, "malformed item (too short)"
    version, clas = struct.unpack("<LL", blob[:8])
    clas &= 0xF
    if version not in (2, 3):
        return None, clas, f"unsupported item version {version}"
    key = class_keys.get(clas)
    if not key:
        return None, clas, "device-only (hardware key)" if clas >= 9 else "no class key"
    n = struct.unpack("<L", blob[8:12])[0]
    if n < 24 or 12 + n + 16 > len(blob):
        return None, clas, "malformed item (bad wrapped-key length)"
    try:
        item_key = aes_key_unwrap(key, blob[12:12 + n])
    except InvalidUnwrap:
        # "...ThisDeviceOnly" items are wrapped with the phone's hardware (UID) key: unreadable outside the phone
        return None, clas, "device-only (hardware key)" if clas >= 9 else "key unwrap failed"
    plain = gcm_decrypt_zero_iv(item_key, blob[12 + n:])
    try:
        if version == 2:
            return plistlib.loads(plain), clas, "ok"
        _tag, _body, end = _tlv(plain, 0)
        if end != len(plain):                      # the DER set must cover the whole plaintext
            raise ValueError("trailing data")
        return dict(der_pairs(plain)), clas, "ok"
    except Exception:
        return None, clas, "could not parse decrypted item"


# ------------------------------------------------------------------ minimal DER
def _tlv(b: bytes, i: int):
    tag = b[i]
    ln = b[i + 1]
    i += 2
    if ln & 0x80:
        k = ln & 0x7F
        ln = int.from_bytes(b[i:i + k], "big")
        i += k
    return tag, b[i:i + ln], i + ln


def _value(tag: int, v: bytes):
    if tag == 0x0C:
        return v.decode("utf-8", "replace")
    if tag == 0x02:
        return int.from_bytes(v, "big", signed=True)
    if tag == 0x01:
        return bool(v and v[0])
    if tag == 0x18:
        return v.decode(errors="replace")
    return v


def der_pairs(b: bytes):
    tag, body, _ = _tlv(b, 0)
    if tag != 0x31:
        raise ValueError("not a DER set")
    i = 0
    while i < len(body):
        t, seq, i = _tlv(body, i)
        if t != 0x30:
            continue
        kt, k, j = _tlv(seq, 0)
        vt, v, _ = _tlv(seq, j)
        yield _value(kt, k), _value(vt, v)


def der_encode_pairs(d: dict) -> bytes:
    """Used by the tests to build synthetic items."""
    def enc(tag, v):
        n = len(v)
        ln = bytes([n]) if n < 128 else bytes([0x80 | ((n.bit_length() + 7) // 8)]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
        return bytes([tag]) + ln + v
    items = b""
    for k, v in d.items():
        val = enc(0x0C, v.encode()) if isinstance(v, str) else enc(0x04, v)
        items += enc(0x30, enc(0x0C, k.encode()) + val)
    return enc(0x31, items)


# ------------------------------------------------------------------ keybag
def class_keys_from_backup(backup_dir: Path, password: str) -> dict:
    from pyiosbackup.keybag import Keybag
    from pyiosbackup.manifest_plist import ManifestPlist
    manifest = ManifestPlist.from_path(backup_dir / "Manifest.plist")
    if not manifest.is_encrypted:
        raise RuntimeError("This backup is not encrypted: iOS leaves the keychain out of unencrypted backups.")
    try:
        kb = Keybag.from_manifest(manifest, password)
    except InvalidUnwrap:
        raise RuntimeError("Wrong backup password.") from None
    keys = getattr(kb, "_wrapping_keys", None)    # pyiosbackup internal: fail clearly if it ever changes
    if not isinstance(keys, dict):
        raise RuntimeError("Unsupported pyiosbackup version (keybag class keys not available).")
    return dict(keys)


def _date(v):
    if isinstance(v, datetime):
        if v.tzinfo is None:                       # plistlib returns naive datetimes that are UTC
            v = v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, str) and len(v) >= 14 and v[:14].isdigit():   # GeneralizedTime 20251206101500Z
        return f"{v[:4]}-{v[4:6]}-{v[6:8]} {v[8:10]}:{v[10:12]}:{v[12:14]}"
    return str(v or "")


def _secret(v) -> tuple[str, str]:
    if v is None:
        return "", ""
    if isinstance(v, str):
        return v, "text"
    try:
        s = v.decode("utf-8")
        if s.isprintable():
            return s, "text"
    except UnicodeDecodeError:
        pass
    return v.hex(), "binary (hex)"


def decrypt_keychain(keychain_plist: Path, class_keys: dict, out_db: Path, store_secrets: bool, log=print) -> dict:
    data = plistlib.loads(keychain_plist.read_bytes())
    tmp = out_db.with_name(out_db.name + ".tmp")     # build aside, then swap in: never leave a half-written db
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        stats = _fill(con, data, class_keys, store_secrets)
        con.commit()
    finally:
        con.close()
    tmp.replace(out_db)
    log(f"   keychain: {stats['decrypted']:,} of {stats['total']:,} items decrypted, "
        f"{stats['device_only']:,} device-only, {stats['failed']:,} failed")
    return stats


def _fill(con, data: dict, class_keys: dict, store_secrets: bool) -> dict:
    con.executescript(SCHEMA)
    stats = {"total": 0, "decrypted": 0, "device_only": 0, "failed": 0}
    for kind in ("genp", "inet", "cert", "keys"):
        for it in data.get(kind, []):
            stats["total"] += 1
            item, clas, status = decrypt_item(it.get("v_Data", b"") if isinstance(it, dict) else b"", class_keys)
            if item is None:
                stats["device_only" if "device-only" in status else "failed"] += 1
                con.execute("insert into keychain(kind, cls, status) values (?,?,?)",
                            (KINDS[kind], CLASSES.get(clas, str(clas)), status))
                continue
            stats["decrypted"] += 1
            secret, skind = _secret(item.get("v_Data"))
            con.execute("insert into keychain values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                KINDS[kind], CLASSES.get(clas, str(clas)), str(item.get("agrp", "")), str(item.get("svce", "")),
                _s(item.get("acct")), str(item.get("labl", "")), str(item.get("srvr", "")), str(item.get("ptcl", "")),
                _date(item.get("cdat")), _date(item.get("mdat")), len(item.get("v_Data") or b""), skind,
                secret if store_secrets else "", "ok"))
    for k, v in {**stats, "secrets_stored": store_secrets,
                 "decrypted_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")}.items():
        con.execute("insert into keychain_info values (?,?)", (k, str(v)))
    return stats


def _s(v):
    if isinstance(v, bytes):
        try:
            return v.decode()
        except UnicodeDecodeError:
            return v.hex()
    return str(v or "")


def run(case, password: str, store_secrets: bool = False, log=print) -> dict:
    src = case.backup_dir
    if not src:
        raise RuntimeError("No backup in this case.")
    # the keybag lives in the ORIGINAL encrypted backup's Manifest.plist
    candidates = [src, case.path / "backup" / (case.meta.get("udid") or "-")]
    enc = next((c for c in candidates if (c / "Manifest.plist").exists() and
                plistlib.loads((c / "Manifest.plist").read_bytes()).get("IsEncrypted")), None)
    if not enc:
        raise RuntimeError("The original ENCRYPTED backup (Manifest.plist with its keybag) is needed. "
                           "For imported decrypted copies, import the encrypted backup instead.")
    keys = class_keys_from_backup(enc, password)
    h = hashlib.sha1(b"KeychainDomain-keychain-backup.plist").hexdigest()
    kc = case.decrypted_dir / h[:2] / h if case.decrypted_dir else None
    if not kc or not kc.exists():
        raise RuntimeError("keychain-backup.plist not found in the decrypted backup.")
    return decrypt_keychain(kc, keys, case.path / "keychain.db", store_secrets, log)
