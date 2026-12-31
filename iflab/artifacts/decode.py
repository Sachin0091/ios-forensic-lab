"""Decoders for the formats iOS apps store data in: property lists and keyed archives, attributed text, MMKV,
binary cookies, Chromium session files, protobuf, and file types by content."""
import base64
import ctypes
import datetime as dt
import gzip
import json
import plistlib
import re
import shutil
import struct
import sys
import uuid
from pathlib import Path

try:
    _clonefile = ctypes.CDLL(None).clonefile if sys.platform == "darwin" else None
except AttributeError:
    _clonefile = None


def clone(src: Path, dst: Path):
    """Copy-on-write clone on APFS, a normal copy elsewhere."""
    if not (_clonefile and _clonefile(bytes(src), bytes(dst), 0) == 0):
        shutil.copyfile(src, dst)
    dst.chmod(0o600)


# ------------------------------------------------------------------ property lists
def unarchive(root: dict):
    """NSKeyedArchiver -> plain dicts and lists. Class names are kept only for unknown classes."""
    objs = root["$objects"]

    def go(o, depth, trail):
        if isinstance(o, plistlib.UID):
            i = o.data
            if i in trail or i >= len(objs):
                return None                               # circular reference
            return go(objs[i], depth, trail | {i})
        if depth > 40 or o == "$null":
            return None
        if isinstance(o, dict):
            if "NS.keys" in o and "NS.objects" in o:
                return {str(go(k, depth + 1, trail)): go(v, depth + 1, trail) for k, v in zip(o["NS.keys"], o["NS.objects"])}
            if "NS.objects" in o:
                return [go(v, depth + 1, trail) for v in o["NS.objects"]]
            for k in ("NS.string", "NS.data", "NS.bytes"):
                if k in o:
                    v = go(o[k], depth + 1, trail)
                    return v.decode("utf-8", "replace") if k != "NS.data" and isinstance(v, bytes) else v
            if "NS.time" in o:
                try:
                    return dt.datetime(2001, 1, 1) + dt.timedelta(seconds=o["NS.time"])
                except (OverflowError, ValueError):
                    return None
            if "NS.uuidbytes" in o:
                return str(uuid.UUID(bytes=o["NS.uuidbytes"])).upper()
            if "NS.relative" in o:
                return (go(o.get("NS.base"), depth + 1, trail) or "") + (go(o["NS.relative"], depth + 1, trail) or "")
            return {k: go(v, depth + 1, trail) for k, v in o.items() if k != "$class"}
        if isinstance(o, list):
            return [go(v, depth + 1, trail) for v in o]
        return o
    top = root["$top"]
    return go(top["root"], 0, frozenset()) if set(top) == {"root"} else {k: go(v, 0, frozenset()) for k, v in top.items()}


def plist(data: bytes):
    if not data or not (data[:6] == b"bplist" or b"<plist" in data[:400]):
        return None
    try:
        v = plistlib.loads(data)
        return unarchive(v) if isinstance(v, dict) and "$objects" in v and "$top" in v else v
    except Exception:
        return None


def simplify(v, depth=0):
    """JSON-safe copy: nested property lists are opened, other binary data is described."""
    if depth > 30:
        return "..."
    if isinstance(v, dict):
        return {str(k): simplify(x, depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [simplify(x, depth + 1) for x in v]
    if isinstance(v, (bytes, bytearray)):
        inner = plist(bytes(v))
        return simplify(inner, depth + 1) if inner is not None else blob_text(bytes(v))
    if isinstance(v, dt.datetime):
        return v.isoformat(" ", "seconds") + " UTC"
    if isinstance(v, plistlib.UID):
        return v.data
    if isinstance(v, float) and v != v:
        return None
    return v


def dumps(v) -> str:
    return json.dumps(simplify(v), ensure_ascii=False, default=str)


def blob_text(b: bytes) -> str:
    """Readable form of binary data."""
    if not b:
        return ""
    p = plist(b)
    if p is not None:
        return dumps(p)
    if b[:2] == b"\x1f\x8b":
        try:
            return blob_text(gzip.decompress(b))
        except Exception:
            pass
    try:
        s = b.decode("utf-8")
        if s.isprintable() or all(c.isprintable() or c in "\r\n\t" for c in s):
            return s
    except UnicodeDecodeError:
        pass
    if len(b) == 16:
        return str(uuid.UUID(bytes=b)).upper()
    return f"<{len(b):,} bytes> {b[:24].hex()}{'...' if len(b) > 24 else ''}"


def flatten(v, prefix="", depth=0):
    """(path, value) pairs of a nested structure."""
    if isinstance(v, dict) and v and depth < 12:
        for k, x in v.items():
            yield from flatten(x, f"{prefix}{' > ' if prefix else ''}{k}", depth + 1)
    elif isinstance(v, (list, tuple)) and v and depth < 12 and any(isinstance(x, (dict, list)) for x in v):
        for i, x in enumerate(v):
            yield from flatten(x, f"{prefix}[{i}]", depth + 1)
    else:
        yield prefix, v


# ------------------------------------------------------------------ text
def attributed(blob) -> str:
    """Plain text of an NSAttributedString 'streamtyped' blob (Messages)."""
    if not blob:
        return ""
    b = bytes(blob)
    i = b.find(b"NSString")
    j = b.find(b"\x2b", i + 8) if i >= 0 else -1
    if j < 0:
        return ""
    b = b[j + 1:]
    n, s = (b[0], 1) if b else (0, 1)
    if n == 0x81:
        n, s = int.from_bytes(b[1:3], "little"), 3
    elif n == 0x82:
        n, s = int.from_bytes(b[1:5], "little"), 5
    return b[s:s + n].decode("utf-8", "replace")


# ------------------------------------------------------------------ protobuf (no schema)
def varint(b: bytes, i: int):
    r = s = 0
    while True:
        c = b[i]
        i += 1
        r |= (c & 0x7F) << s
        s += 7
        if not c & 0x80:
            return r, i
        if s > 63:
            raise ValueError("varint")


def protobuf(b: bytes) -> list:
    """[(field, wire type, value)]; raises ValueError / IndexError when b is not a protobuf message."""
    i, out = 0, []
    while i < len(b):
        k, i = varint(b, i)
        f, w = k >> 3, k & 7
        if not f:
            raise ValueError("field 0")
        if w == 0:
            v, i = varint(b, i)
        elif w == 2:
            n, i = varint(b, i)
            v, i = b[i:i + n], i + n
        elif w in (1, 5):
            n = 8 if w == 1 else 4
            v, i = b[i:i + n], i + n
        else:
            raise ValueError("wire type")
        if i > len(b):
            raise ValueError("truncated")
        out.append((f, w, v))
    return out


def pb_get(msg: bytes, *path, default=None):
    """First value at a field path, e.g. pb_get(data, 4, 1)."""
    for f in path:
        try:
            msg = next((v for n, _, v in protobuf(msg) if n == f), None)
        except (ValueError, IndexError):
            return default
        if msg is None:
            return default
    return msg


# ------------------------------------------------------------------ MMKV key-value stores
def mmkv(data: bytes) -> list[tuple[str, bytes, bool]]:
    """[(key, raw value, current)] - the file is append-only, so overwritten values are still in it."""
    if len(data) < 8:
        return []
    size = int.from_bytes(data[:4], "little")
    if not 0 < size <= len(data) - 4:
        return []
    b, out = data[4:4 + size], []
    try:
        _, i = varint(b, 0)                              # placeholder for the item size
        while i < len(b):
            n, i = varint(b, i)
            if not 0 < n <= 2048 or i + n > len(b):
                return []
            key = b[i:i + n].decode("utf-8")
            n, i = varint(b, i + n)
            if i + n > len(b):
                return []
            out.append((key, b[i:i + n]))
            i += n
    except (IndexError, ValueError, UnicodeDecodeError):
        return []                                        # encrypted, or not MMKV
    last = {k: j for j, (k, _) in enumerate(out)}
    return [(k, v, last[k] == j) for j, (k, v) in enumerate(out)]


def mmkv_value(raw: bytes):
    """MMKV does not store types: show text when it is text, else the number, else a description."""
    if not raw:
        return "(removed)"
    try:
        n, i = varint(raw, 0)
        if i + n == len(raw):
            s = raw[i:].decode("utf-8")
            if all(c.isprintable() or c in "\r\n\t" for c in s):
                return s
        if i == len(raw):
            return n
    except (IndexError, ValueError, UnicodeDecodeError):
        pass
    if len(raw) == 8:
        return struct.unpack("<d", raw)[0]
    return blob_text(raw)


# ------------------------------------------------------------------ binary cookies
def cookies(data: bytes):
    """(created, expires, host, name, path, value, flags) from Cookies.binarycookies; times in Apple epoch."""
    if data[:4] != b"cook":
        return
    pages = struct.unpack(">i", data[4:8])[0]
    sizes = struct.unpack(f">{pages}i", data[8:8 + 4 * pages])
    at = 8 + 4 * pages

    def text(rec, off):
        return rec[off:rec.find(b"\0", off)].decode("utf-8", "replace")
    for size in sizes:
        page = data[at:at + size]
        at += size
        n = struct.unpack("<i", page[4:8])[0]
        for off in struct.unpack(f"<{n}i", page[8:8 + 4 * n]):
            rec = page[off:]
            if len(rec) < 56:
                continue
            rec = rec[:struct.unpack("<i", rec[:4])[0]]
            flags, = struct.unpack("<i", rec[8:12])
            host, name, path, value = struct.unpack("<4i", rec[16:32])
            expires, created = struct.unpack("<2d", rec[40:56])
            yield (created, expires, text(rec, host), text(rec, name), text(rec, path), text(rec, value),
                   ", ".join(t for bit, t in ((1, "Secure"), (4, "HttpOnly")) if flags & bit))


# ------------------------------------------------------------------ file types by content
_MAGIC = [(b"SQLite format 3\0", "SQLite database"), (b"bplist", "Property list"), (b"\xff\xd8\xff", "JPEG image"),
          (b"\x89PNG", "PNG image"), (b"GIF8", "GIF image"), (b"%PDF", "PDF document"), (b"PK\x03\x04", "ZIP archive"),
          (b"\x1f\x8b", "GZIP archive"), (b"cook", "Cookies"), (b"ID3", "MP3 audio"), (b"OggS", "Ogg audio"),
          (b"caff", "CAF audio"), (b"AAPL\r\n\x1a\n", "ATX texture"), (b"\xabKTX", "KTX texture"), (b"{\\rtf", "RTF document"),
          (b"\xca\xfe\xba\xbe", "Mach-O binary"), (b"\xcf\xfa\xed\xfe", "Mach-O binary"), (b"wOFF", "Font"), (b"wOF2", "Font"),
          (b"streamtyped", "Typed stream"), (b"SEGB", "Biome stream"), (b"#!AMR", "AMR audio"), (b"fLaC", "FLAC audio")]
_FTYP = {b"heic": "HEIC image", b"heix": "HEIC image", b"mif1": "HEIF image", b"avif": "AVIF image", b"qt  ": "QuickTime video",
         b"M4A ": "M4A audio", b"M4V ": "MP4 video", b"3gp4": "3GP video", b"3gp5": "3GP video"}
MEDIA = ("image", "video", "audio", "document", "texture")


def magic_bytes(h: bytes, path: str = "") -> str:
    if not h:
        return "Empty file"
    if h[4:8] == b"ftyp":
        return _FTYP.get(h[8:12], "MP4 video")
    if h[:4] == b"RIFF":
        return {b"WEBP": "WebP image", b"WAVE": "WAV audio", b"AVI ": "AVI video"}.get(h[8:12], "RIFF file")
    for m, name in _MAGIC:
        if h.startswith(m):
            return name
    s = h.lstrip(b"\xef\xbb\xbf \r\n\t")
    if s[:1] in (b"{", b"[") and b"\0" not in h:
        return "JSON"
    if s[:5] == b"<?xml" or s[:6] == b"<plist":
        return "Property list" if b"plist" in h else "XML"
    if s[:5].lower() in (b"<html", b"<!doc"):
        return "HTML"
    try:
        h.decode("utf-8")
        return "Text" if b"\0" not in h else "Binary data"
    except UnicodeDecodeError as e:
        if e.start >= len(h) - 4 and b"\0" not in h:     # a character cut in half by the sample
            return "Text"
    return "Binary data"


def magic(p: Path, path: str = "") -> str:
    try:
        with open(p, "rb") as f:
            return magic_bytes(f.read(512), path)
    except OSError:
        return "Unreadable"


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hostname(url: str) -> str:
    m = re.match(r"[a-z][\w+.-]*://(?:[^/@]*@)?([^/:?#]+)", url or "", re.I)
    return m[1].lower() if m else ""
