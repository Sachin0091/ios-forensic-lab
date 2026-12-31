"""Turns every supported acquisition into one layout - the working copy the analysis reads:

    decrypted/Manifest.db         Files(fileID, domain, relativePath, flags, file)
    decrypted/ab/abcdef...        file contents, named by SHA-1 of "domain-relativePath"

which is how iOS 10 and later write backups. Everything after this step is the same for every phone and source.

  source                                                        from
  backup, iOS 10.2 and later                                    decrypted by mvt (pipeline)
  backup, iOS 10.0 - 10.1 (Manifest.db, older key derivation)    here
  backup, iOS 4 - 9 (Manifest.mbdb), encrypted or not            here
  full file system as .zip, .tar, .tar.gz or a folder            here, e.g. made by a checkm8 or agent based tool

The source is only read. Contents are cloned where the disk allows it, so unencrypted sources take no extra space.
"""
import hashlib
import plistlib
import re
import shutil
import sqlite3
import struct
import tarfile
import zipfile
from pathlib import Path

from .artifacts.decode import clone

ARCHIVES = (".zip", ".tar", ".tar.gz", ".tgz")


class SourceError(RuntimeError):
    pass


def detect(p: Path) -> str:
    """'backup', 'old-backup', 'archive', 'filesystem' or '' """
    if p.is_file():
        return "archive" if p.name.lower().endswith(ARCHIVES) and not p.name.startswith("sysdiagnose_") else ""
    if (p / "Manifest.db").exists():
        return "backup"
    if (p / "Manifest.mbdb").exists():
        return "old-backup"
    if p.is_dir():
        for probe in ("private/var/mobile", "var/mobile", "mobile/Library", "filesystem/private/var/mobile", "filesystem1/private/var/mobile",
                      "filesystem2/mobile"):
            if (p / probe).is_dir():
                return "filesystem"
    return ""


def find(p: Path) -> tuple[Path, str]:
    """Accept the folder itself, or a folder that contains exactly one backup."""
    kind = detect(p)
    if kind or not p.is_dir():
        return p, kind
    subs = [x.parent for n in ("Manifest.db", "Manifest.mbdb") for x in p.glob(f"*/{n}")]
    return (subs[0], detect(subs[0])) if len(subs) == 1 else (p, "")


# ------------------------------------------------------------------ writing the working copy
class Writer:
    def __init__(self, dest: Path):
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        self.dest = dest
        self.con = sqlite3.connect(dest / "Manifest.db")
        self.con.execute("create table Files (fileID text primary key, domain text, relativePath text, flags integer, file blob)")
        self.n = 0

    def slot(self, domain: str, rel: str) -> tuple[str, Path]:
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        d = self.dest / fid[:2]
        d.mkdir(exist_ok=True)
        return fid, d / fid

    def row(self, fid, domain, rel, size, mtime, birth=0, digest=None):
        meta = {"Size": size, "LastModified": int(mtime or 0), "Birth": int(birth or mtime or 0), "Mode": 0o100644, "UserID": 501, "GroupID": 501,
                "RelativePath": rel}
        if digest:
            meta["Digest"] = digest
        blob = plistlib.dumps({"$version": 100000, "$archiver": "iFLab", "$objects": ["$null", meta], "$top": {}}, fmt=plistlib.FMT_BINARY)
        self.con.execute("insert or replace into Files values (?,?,?,1,?)", (fid, domain, rel, blob))
        self.n += 1

    def close(self):
        self.con.commit()
        self.con.close()
        if not self.n:
            raise SourceError("No iPhone files were found in this source.")


# ------------------------------------------------------------------ keys of backups made before iOS 10.2
class Keys:
    """Class keys of a backup keybag. iOS 10.2 added a second derivation round (DPSL / DPIC); older bags lack it."""

    def __init__(self, blob: bytes, password: str):
        from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap
        self._unwrap = aes_key_unwrap
        attrs, classes, cur, seen_uuid = {}, [], None, False
        i = 0
        while i + 8 <= len(blob):
            tag, n = blob[i:i + 4], struct.unpack(">L", blob[i + 4:i + 8])[0]
            v = blob[i + 8:i + 8 + n]
            i += 8 + n
            if tag == b"UUID":
                if seen_uuid:
                    cur = {}
                    classes.append(cur)
                seen_uuid = True
            elif cur is not None:
                cur[tag] = v
            else:
                attrs[tag] = v
        pw, num = password.encode(), lambda t: struct.unpack(">L", attrs[t])[0]
        if b"DPSL" in attrs:
            pw = hashlib.pbkdf2_hmac("sha256", pw, attrs[b"DPSL"], num(b"DPIC"), 32)
        kek = hashlib.pbkdf2_hmac("sha1", pw, attrs[b"SALT"], num(b"ITER"), 32)
        self.classes = {}
        for c in classes:
            if b"WPKY" in c and struct.unpack(">L", c[b"WRAP"])[0] & 2:
                try:
                    self.classes[struct.unpack(">L", c[b"CLAS"])[0]] = aes_key_unwrap(kek, c[b"WPKY"])
                except InvalidUnwrap:
                    raise SourceError("Decryption failed - most likely a wrong backup password.") from None

    def file_key(self, wrapped: bytes) -> bytes:
        """wrapped: 4 bytes protection class (little endian) + 40 bytes wrapped key"""
        return self._unwrap(self.classes[struct.unpack("<L", wrapped[:4])[0]], wrapped[4:44])


def _decrypt_file(src: Path, dst: Path, key: bytes, size: int):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    dec = Cipher(algorithms.AES(key), modes.CBC(b"\0" * 16)).decryptor()
    with open(src, "rb") as f, open(dst, "wb") as out:
        while chunk := f.read(1 << 20):
            out.write(dec.update(chunk[:len(chunk) // 16 * 16]))
        out.truncate(size)


def needs_old_keys(src: Path) -> bool:
    """True for encrypted backups whose keybag predates iOS 10.2 (mvt can't open those)."""
    try:
        m = plistlib.loads((src / "Manifest.plist").read_bytes())
        return bool(m.get("IsEncrypted")) and b"DPSL" not in m["BackupKeyBag"]
    except Exception:
        return False


def is_encrypted(src: Path) -> bool:
    try:
        return bool(plistlib.loads((src / "Manifest.plist").read_bytes()).get("IsEncrypted"))
    except Exception:
        return False


# ------------------------------------------------------------------ iOS 4 - 9: Manifest.mbdb
def read_mbdb(data: bytes):
    """Yields dicts with domain, path, digest, key, mode, mtime, birth, size."""
    if data[:4] != b"mbdb":
        raise SourceError("Manifest.mbdb is damaged.")
    i = 6

    def text():
        nonlocal i
        n = struct.unpack(">H", data[i:i + 2])[0]
        i += 2
        if n == 0xFFFF:
            return b""
        i += n
        return data[i - n:i]
    while i < len(data):
        domain, path, _link, digest, key = (text() for _ in range(5))
        mode, _inode, _uid, _gid, mtime, _atime, ctime, size, _cls, props = struct.unpack(">HQLLLLLQBB", data[i:i + 40])
        i += 40
        for _ in range(props):
            text()
            text()
        yield {"domain": domain.decode("utf-8", "replace"), "path": path.decode("utf-8", "replace"), "digest": digest, "key": key, "mode": mode,
               "mtime": mtime, "birth": ctime, "size": size}


def convert_old_backup(src: Path, dest: Path, password: str = "", log=print, progress=None) -> dict:
    keys = None
    if is_encrypted(src):
        if not password:
            raise SourceError("This backup is encrypted - enter its backup password.")
        keys = Keys(plistlib.loads((src / "Manifest.plist").read_bytes())["BackupKeyBag"], password)
    items = [r for r in read_mbdb((src / "Manifest.mbdb").read_bytes()) if r["mode"] & 0xF000 == 0x8000]
    w, missing = Writer(dest), 0
    for n, r in enumerate(items):
        fid, out = w.slot(r["domain"], r["path"])
        raw = src / fid
        if not raw.exists():
            missing += 1
            continue
        if keys and len(r["key"]) >= 44:
            _decrypt_file(raw, out, keys.file_key(r["key"]), r["size"])
        else:
            clone(raw, out)
        w.row(fid, r["domain"], r["path"], r["size"], r["mtime"], r["birth"], r["digest"] if len(r["digest"]) == 20 else None)
        if progress and n % 200 == 0:
            progress(n / len(items) * 100)
    w.close()
    for name in ("Info.plist", "Status.plist", "Manifest.plist"):
        if (src / name).exists():
            shutil.copyfile(src / name, dest / name)
    log(f"   {w.n:,} files read from an iOS 4-9 backup" + (f"; {missing:,} listed files are not in the backup folder" if missing else ""))
    return {"files": w.n, "missing": missing}


def convert_ios10_backup(src: Path, dest: Path, password: str, log=print, progress=None) -> dict:
    """iOS 10.0 and 10.1: Manifest.db is not encrypted, the files are, with the older key derivation."""
    keys = Keys(plistlib.loads((src / "Manifest.plist").read_bytes())["BackupKeyBag"], password)
    con = sqlite3.connect(f"file:{src / 'Manifest.db'}?mode=ro&immutable=1", uri=True)
    items = con.execute("select fileID, domain, relativePath, file from Files where flags = 1").fetchall()
    con.close()
    w, missing = Writer(dest), 0
    for n, (fid, domain, rel, blob) in enumerate(items):
        objs = plistlib.loads(blob)["$objects"]
        meta = objs[1]
        raw = src / fid[:2] / fid
        if not raw.exists():
            missing += 1
            continue
        _, out = w.slot(domain, rel)
        ref = meta.get("EncryptionKey")
        k = objs[ref.data] if ref is not None else None
        k = k.get("NS.data") if isinstance(k, dict) else k
        if k:
            _decrypt_file(raw, out, keys.file_key(k), meta.get("Size", 0))
        else:
            clone(raw, out)
        w.con.execute("insert or replace into Files values (?,?,?,1,?)", (fid, domain, rel, blob))
        w.n += 1
        if progress and n % 200 == 0:
            progress(n / len(items) * 100)
    w.close()
    for name in ("Info.plist", "Status.plist", "Manifest.plist"):
        if (src / name).exists():
            shutil.copyfile(src / name, dest / name)
    log(f"   {w.n:,} files decrypted" + (f"; {missing:,} missing" if missing else ""))
    return {"files": w.n, "missing": missing}


# ------------------------------------------------------------------ full file system
_CONTAINERS = [("mobile/Containers/Data/Application/", "AppDomain-"), ("mobile/Containers/Data/PluginKitPlugin/", "AppDomainPlugin-"),
               ("mobile/Containers/Shared/AppGroup/", "AppDomainGroup-"), ("containers/Data/System/", "SysContainerDomain-"),
               ("containers/Shared/SystemGroup/", "SysSharedContainerDomain-"), ("mobile/Applications/", "AppDomain-")]
_FOLDERS = [("mobile/Media/PhotoData/", "CameraRollDomain", "Media/PhotoData/"), ("mobile/Media/DCIM/", "CameraRollDomain", "Media/DCIM/"),
            ("mobile/Media/PhotoStreamsData/", "CameraRollDomain", "Media/PhotoStreamsData/"), ("mobile/Media/", "MediaDomain", "Media/"),
            ("mobile/Library/Health/", "HealthDomain", "Health/"), ("mobile/Library/Keyboard/", "KeyboardDomain", "Library/Keyboard/"),
            ("mobile/Library/homed/", "HomeKitDomain", "Library/homed/"), ("mobile/", "HomeDomain", ""), ("wireless/", "WirelessDomain", ""),
            ("root/", "RootDomain", ""), ("Keychains/", "KeychainDomain", ""), ("preferences/", "SystemPreferencesDomain", ""),
            ("installd/", "InstallDomain", "")]
_TOP = re.compile(r"(?:^|/)(?:private/)?var/(.+)$")
_BARE = re.compile(r"(?:^|/)((?:mobile/(?:Library|Media|Containers|Applications)|wireless/Library|root/Library|containers/(?:Data|Shared)|preferences/SystemConfiguration)/.+)$")
_SKIP = re.compile(r"(?:^|/)(?:__MACOSX|\._)|/\.DS_Store$")
METADATA = ".com.apple.mobile_container_manager.metadata.plist"


def var_path(path: str) -> str | None:
    """Path below /private/var, wherever the tool that made the dump put it. None for system files outside it."""
    p = path.replace("\\", "/").lstrip("/")
    m = _TOP.search(p) or _BARE.search(p)
    return m[1] if m else None


def container_of(v: str):
    """(prefix, container id, rest) when v lies in an app container."""
    for folder, prefix in _CONTAINERS:
        if v.startswith(folder):
            cid, _, rest = v[len(folder):].partition("/")
            return prefix, cid, rest
    return None


def place(v: str | None, path: str, names: dict[str, str]) -> tuple[str, str]:
    """(domain, relative path) in backup terms"""
    if v is None:
        return "SystemDomain", path.lstrip("/")
    c = container_of(v)
    if c:
        prefix, cid, rest = c
        return prefix + names.get(cid, cid), rest
    for folder, domain, head in _FOLDERS:
        if v.startswith(folder):
            return domain, head + v[len(folder):]
    return "VarDomain", v


def _members_folder(root: Path):
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            yield p.relative_to(root).as_posix(), st.st_size, st.st_mtime, (lambda out, p=p: clone(p, out))


def _members_zip(z: zipfile.ZipFile):
    import calendar
    for i in z.infolist():
        if i.is_dir() or (i.external_attr >> 28) == 0xA:                    # folders, symbolic links
            continue
        mtime = calendar.timegm((*i.date_time, 0, 0, 0))
        x, n = i.extra, 0
        while n + 4 <= len(x):                                              # Unix time stamps, when the tool stored them
            tag, size = struct.unpack("<HH", x[n:n + 4])
            if tag == 0x5455 and size >= 5 and x[n + 4] & 1:
                mtime = struct.unpack("<l", x[n + 5:n + 9])[0]
            n += 4 + size

        def write(out, i=i):
            with z.open(i) as f, open(out, "wb") as o:
                shutil.copyfileobj(f, o, 1 << 20)
        yield i.filename, i.file_size, mtime, write


def _members_tar(t: tarfile.TarFile):
    for m in t:
        if m.isreg():
            def write(out, m=m):
                with t.extractfile(m) as f, open(out, "wb") as o:
                    shutil.copyfileobj(f, o, 1 << 20)
            yield m.name, m.size, m.mtime, write


def convert_filesystem(src: Path, dest: Path, log=print, progress=None) -> dict:
    """Full file system dump. Files are stored under temporary names first: an app container's bundle id is known only
    after its metadata file has been read, which can come late in an archive."""
    w = Writer(dest)
    tmp = dest / "incoming"
    tmp.mkdir()
    closer, total = None, 0
    if src.is_dir():
        members = _members_folder(src)
    elif src.name.lower().endswith(".zip"):
        closer = zipfile.ZipFile(src)
        members, total = _members_zip(closer), sum(i.file_size for i in closer.infolist())
    else:
        closer = tarfile.open(src, "r|*")                                   # read once, front to back
        members, total = _members_tar(closer), 0
    free = shutil.disk_usage(dest).free
    if total and total > free * 0.95:
        raise SourceError(f"Unpacking needs {total / 1e9:.0f} GB and {free / 1e9:.0f} GB is free.")
    rows, names, skipped, done = [], {}, 0, 0
    try:
        for path, size, mtime, write in members:
            if _SKIP.search(path):
                continue
            v = var_path(path)
            out = tmp / str(len(rows))
            try:
                write(out)
            except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, tarfile.TarError) as e:
                skipped += 1
                out.unlink(missing_ok=True)
                if skipped <= 5:
                    log(f"   ! {path}: {e}")
                continue
            rows.append((path, v, size, mtime))
            c = container_of(v) if v else None
            if c and c[2] in (METADATA, "iTunesMetadata.plist"):
                try:
                    d = plistlib.loads(out.read_bytes())
                    name = d.get("MCMMetadataIdentifier") or d.get("softwareVersionBundleId")
                    if name:
                        names[c[1]] = name
                except Exception:
                    pass
            done += size
            if progress and len(rows) % 200 == 0:
                progress(done / total * 95 if total else min(95.0, len(rows) / 5000))
    finally:
        if closer:
            closer.close()
    for n, (path, v, size, mtime) in enumerate(rows):
        domain, rel = place(v, path, names)
        fid, out = w.slot(domain, rel)
        (tmp / str(n)).replace(out)
        w.row(fid, domain, rel, size, mtime)
    shutil.rmtree(tmp)
    w.close()
    log(f"   {w.n:,} files, {len(names)} app containers identified" + (f"; {skipped:,} could not be read" if skipped else ""))
    return {"files": w.n, "containers": len(names), "skipped": skipped}


def facts(root: Path) -> dict:
    """Name, model and iOS version from the working copy, for sources that have no Info.plist."""
    def load(domain, rel):
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        try:
            return plistlib.loads((root / fid[:2] / fid).read_bytes())
        except Exception:
            return {}
    out = {}
    con = sqlite3.connect(f"file:{root / 'Manifest.db'}?mode=ro&immutable=1", uri=True)
    try:
        for d, r in con.execute("select domain, relativePath from Files where relativePath like '%SystemVersion.plist' or relativePath like '%data_ark.plist' "
                                "or relativePath like '%SystemConfiguration/preferences.plist'"):
            p = load(d, r)
            if r.endswith("SystemVersion.plist") and p.get("ProductVersion"):
                out["ios"] = p["ProductVersion"]
            elif r.endswith("data_ark.plist"):
                out.setdefault("device_name", p.get("-DeviceName"))
            elif isinstance(p.get("System"), dict):
                out.setdefault("device_name", (p["System"].get("System") or {}).get("ComputerName"))
                out.setdefault("product_type", p.get("Model"))
    finally:
        con.close()
    return {k: v for k, v in out.items() if v}
