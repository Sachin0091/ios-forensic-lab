"""Artifact engine: runs every extractor in this package over the decrypted working copy.

An extractor is either
  * a query     sql(...)        one SELECT over one or more databases, with a type for every time column, or
  * a function  @artifact(...)  a generator that receives a Source and yields rows (plists, binary formats...)

Rules that keep the results usable as evidence:
  * nothing is ever written to the working copy: databases are opened immutable; one that has a write-ahead log is
    cloned to a temporary folder first, so its newest rows are included too
  * every row keeps a link to the file it came from, and every source file is listed with its SHA-256
  * columns that this iOS version doesn't have are left empty instead of failing the whole table
Results go to <case>/artifacts.db: catalog (one row per extractor), sources, and one table per extractor.
"""
import fnmatch
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import namedtuple
from pathlib import Path

from ..analysis.common import app_of, open_ro, to_utc
from . import decode

File = namedtuple("File", "fid domain path app local mtime size")
REGISTRY: dict[str, "Artifact"] = {}
CATEGORIES = ["Communication", "Contacts & calendar", "Web & search", "Photos & media", "Location", "Health & fitness",
              "App activity", "Device & system", "Network & connections", "Accounts & settings", "Files & cloud", "Apple Watch",
              "Third-party apps", "Files"]
CHROMIUM_EPOCH = 11644473600


class Artifact:
    def __init__(self, key, category, name, about, columns, fn, timeline="", search=True):
        assert category in CATEGORIES, category
        self.key, self.category, self.name, self.about = key, category, name, about
        self.columns = [(c, "") if isinstance(c, str) else c for c in columns]      # [(title, kind)]
        self.fn, self.timeline, self.search = fn, timeline, search
        assert key not in REGISTRY, key
        REGISTRY[key] = self


def artifact(key, category, name, about, columns, timeline="", search=True):
    """Decorator for function extractors. Column kinds: t:apple, t:unix, t:webkit, t:auto, yes (0/1), json, or ''."""
    def deco(fn):
        Artifact(key, category, name, about, columns, fn, timeline, search)
        return fn
    return deco


def sql(key, category, name, about, files, query, columns, timeline="", search=True):
    """A query extractor. files: glob or list of globs on 'Domain/path'. Rows of all matching databases are combined."""
    globs = [files] if isinstance(files, str) else files
    queries = [query] if isinstance(query, str) else query              # newest schema first; the first that fits is used

    def run(src):
        for f in src.files(*globs):
            for q in queries:
                if len(queries) > 1 and not _fits(src, f, q):
                    continue
                yield from src.query(f, q)
                break
    Artifact(key, category, name, about, columns, run, timeline, search)


def _fits(src, f, q) -> bool:
    return all(t in src.tables(f) for t in re.findall(r"\bfrom (\w+)", q)[:1])


class Source:
    """What an extractor can read. Remembers which files it used."""

    def __init__(self, ctx, con, files, work: Path, digests: dict):
        self.ctx, self.con, self.all, self.work, self.digests = ctx, con, files, work, digests
        self.full = [(f"{f.domain}/{f.path}", f) for f in files]
        self.by = {k: f for k, f in self.full}
        self.used: dict[str, int] = {}
        self.current = None
        self._match, self._dbs, self._tables, self.notes = {}, {}, {}, []

    # -- finding files
    def files(self, *globs) -> list[File]:
        out, seen = [], set()
        for g in globs:
            if g not in self._match:
                if not re.search(r"[*?\[]", g):
                    self._match[g] = [self.by[g]] if g in self.by else []
                else:
                    rx = re.compile(fnmatch.translate(g))
                    self._match[g] = [f for k, f in self.full if rx.match(k)]
            for f in self._match[g]:
                if f.fid not in seen:
                    seen.add(f.fid)
                    out.append(f)
        return out

    def use(self, f: File):
        """Mark f as the file the next rows come from."""
        self.current = f.fid
        self.used.setdefault(f.fid, 0)
        return f

    def read(self, f: File) -> bytes:
        self.use(f)
        return f.local.read_bytes()

    def plist(self, f: File):
        """A property list as plain Python values (keyed archives are unpacked). None if it is not one."""
        return decode.plist(self.read(f))

    def json(self, f: File):
        try:
            return json.loads(self.read(f))
        except (ValueError, UnicodeDecodeError):
            return None

    # -- databases
    def db(self, f: File) -> sqlite3.Connection:
        self.use(f)
        if f.fid in self._dbs:
            return self._dbs[f.fid]
        wal = self.by.get(f"{f.domain}/{f.path}-wal")
        if wal and wal.local.stat().st_size > 32:
            d = Path(tempfile.mkdtemp(dir=self.work))
            decode.clone(f.local, d / "db")
            decode.clone(wal.local, d / "db-wal")
            self.used.setdefault(wal.fid, 0)
            con = sqlite3.connect(d / "db")
        else:
            con = open_ro(f.local)
        con.text_factory = lambda b: b.decode("utf-8", "replace")
        self._dbs[f.fid] = con
        return con

    def tables(self, f: File) -> set[str]:
        if f.fid not in self._tables:
            self._tables[f.fid] = self._read_tables(f)
        return self._tables[f.fid]

    def _read_tables(self, f: File) -> set[str]:
        try:
            return {r[0] for r in self.db(f).execute("select name from sqlite_master where type in ('table','view')")}
        except sqlite3.DatabaseError:
            return set()

    def query(self, f: File, q: str, params=()):
        """Run q; columns this iOS version doesn't have become NULL, a missing table gives no rows."""
        con = self.db(f)
        if "ZASSET" in q and "ZASSET" not in self.tables(f):
            q = re.sub(r"\b(from|join) ZASSET\b", r"\1 ZGENERICASSET", q)      # iOS 13 and earlier
        for _ in range(40):
            try:
                cur = con.execute(q, params)
                break
            except sqlite3.OperationalError as e:
                m = re.search(r"no such column: ([\w.]+)", str(e))
                if not m:
                    if re.search("no such table|unknown tokenizer|no such module|no such collation|malformed", str(e)):
                        return
                    raise
                q = re.sub(rf"(?<![\w.]){re.escape(m[1])}(?!\w)", "NULL", q)
            except sqlite3.DatabaseError:
                return                                    # not a readable database (encrypted or damaged)
        else:
            return
        while True:
            try:
                chunk = cur.fetchmany(5000)
            except sqlite3.DatabaseError as e:
                self.notes.append(f"{f.path}: stopped early ({e})")
                return
            if not chunk:
                return
            yield from chunk

    # -- values
    def local(self, v, kind="auto") -> str:
        return self.ctx.local(v, "apple" if kind == "apple" else "auto")[0]

    def app(self, bundle) -> str:
        return self.ctx.name(bundle) if bundle else ""

    def text(self, blob) -> str:
        return decode.attributed(blob)


class _Clock:
    """Fast conversion of numbers to the phone's local time (offset cached per hour)."""

    def __init__(self, ctx):
        self.tz, self.cache, self.max = ctx.tz, {}, ctx.now_limit.timestamp() + 366 * 86400 * 5

    def __call__(self, v, kind):
        if v is None or v == "" or v == 0:
            return ""
        if isinstance(v, str) and v.replace(".", "", 1).lstrip("-").isdigit() and len(v) != 8:
            v = float(v)                                 # numbers stored as text
        if not isinstance(v, (int, float)):
            d = to_utc(v)
            if d is None:
                return ""
            v = d.timestamp()
        elif kind == "apple":
            if v > 1e14:
                v /= 1e9                                 # nanoseconds (Messages)
            v += 978307200
        elif kind == "auto" and 3e8 < v < 9.46e8:
            v += 978307200                               # seconds since 2001 (as Unix time this would be 1979-1999)
        elif kind == "webkit":
            v = v / 1e6 - CHROMIUM_EPOCH
        else:
            while v > 1e11:
                v /= 1e3                                 # ms / us / ns
        if not 946684800 < v < self.max:                 # before 2000 or far in the future: not a real date
            return ""
        h = int(v) // 3600
        off = self.cache.get(h)
        if off is None:
            from datetime import datetime
            off = self.cache[h] = int(datetime.fromtimestamp(h * 3600, self.tz).utcoffset().total_seconds())
        s = int(v) + off
        day = s // 86400
        key = ("d", day)
        ds = self.cache.get(key)
        if ds is None:
            t = time.gmtime(day * 86400)
            ds = self.cache[key] = f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d} "
        s %= 86400
        return f"{ds}{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}"


def _plain(v):
    if isinstance(v, (bytes, bytearray)):
        return decode.blob_text(bytes(v))
    if isinstance(v, (dict, list, tuple, set)):
        return decode.dumps(v)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int) and not -(1 << 63) <= v < 1 << 63:
        return str(v)
    if v is None or isinstance(v, (str, int, float)):
        return v
    return str(v)


SCHEMA = """
create table catalog(key text primary key, category text, name text, about text, columns text, rows int, seconds real,
                     status text, note text, timeline text, search int, first text, last text,
                     empty text);
create table sources(key text, file_id text, domain text, path text, rows int, sha256 text);
create table files(file_id text primary key, domain text, path text, app text, bytes int, modified text, type text,
                   sha256 text, md5 text, tables int, records int);
create index ix_sources on sources(key);
"""


def load():
    """Import the extractor modules once."""
    import importlib
    for name in ("comms", "web", "media", "health", "system", "apps", "older", "anyapp"):
        importlib.import_module(f"{__package__}.{name}")
    return REGISTRY


def list_files(ctx) -> list[File]:
    out = []
    con = open_ro(ctx.root / "Manifest.db")
    for fid, domain, rel, blob in con.execute("select fileID, domain, relativePath, file from Files where flags = 1"):
        p = ctx.root / fid[:2] / fid
        try:
            size = p.stat().st_size
        except OSError:
            continue
        try:
            mtime = plistlib.loads(blob)["$objects"][1].get("LastModified")
        except Exception:
            mtime = None
        out.append(File(fid, domain, rel, app_of(domain), p, mtime, size))
    con.close()
    return out


def _extract(ctx, con, src, artifacts, note, progress) -> int:
    """Run the given extractors one after another into con. Returns how many found data."""
    clock, by_id, digests, found = _Clock(ctx), {f.fid: f for f in src.all}, src.digests, 0
    for i, a in enumerate(artifacts):
        note(f"{a.category}: {a.name}")
        t = time.time()
        src.used, src.current, src.notes = {}, None, []
        n, status, err, lo, hi = 0, "ok", "", "", ""
        kinds = [k for _, k in a.columns]
        filled = [False] * len(kinds)
        first_time = next((j for j, k in enumerate(kinds) if k.startswith("t:")), None)
        tbl = "a_" + a.key
        con.execute(f"create table {tbl}({', '.join(f'c{j}' for j in range(len(kinds)))}, src int)")
        ids: dict[str, int] = {}
        ins = f"insert into {tbl} values ({','.join('?' * (len(kinds) + 1))})"

        def rows():
            nonlocal n, lo, hi
            for r in a.fn(src):
                out = []
                for v, k in zip(r, kinds):
                    if k.startswith("t:"):
                        v = clock(v, k[2:])
                    elif k == "yes":
                        v = "" if v is None else ("yes" if v else "no")
                    elif v.__class__ not in (str, int, float) or v.__class__ is int:
                        v = _plain(v)
                    out.append(v)
                if len(out) != len(kinds):
                    raise ValueError(f"{a.key}: {len(out)} values for {len(kinds)} columns")
                if first_time is not None and out[first_time]:
                    ts = out[first_time]
                    lo = ts if not lo or ts < lo else lo
                    hi = ts if ts > hi else hi
                for j, v in enumerate(out):
                    if not filled[j] and v is not None and v != "":
                        filled[j] = True
                fid = src.current
                if fid is not None:
                    src.used[fid] = src.used.get(fid, 0) + 1
                n += 1
                yield (*out, ids.setdefault(fid, len(ids)))
        try:
            con.executemany(ins, rows())
        except Exception as e:                       # one broken extractor must not stop the others
            status, err = "error", f"{type(e).__name__}: {e}"
            ctx.log(f"   ! {a.name}: {err}")
        if n and first_time is not None:
            con.execute(f"create index ix_{a.key} on {tbl}(c{first_time})")
        for fid, cnt in src.used.items():
            f = by_id.get(fid)
            if f:
                con.execute("insert into sources values (?,?,?,?,?,?)",
                            (a.key, fid, f.domain, f.path, cnt, (digests.get(fid) or ("",))[0]))
        # position of each source in the table's src column
        con.execute(f"create table s_{a.key}(id integer primary key, file_id text)")
        con.executemany(f"insert into s_{a.key} values (?,?)", [(v, k) for k, v in ids.items() if k])
        if not n and status == "ok":
            status = "empty" if src.used else "absent"
            con.execute(f"drop table {tbl}")
            con.execute(f"drop table s_{a.key}")
        con.execute("insert into catalog values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (a.key, a.category, a.name, a.about, json.dumps(a.columns), n, round(time.time() - t, 2), status,
                     "; ".join([err] * bool(err) + src.notes)[:500], a.timeline, int(a.search), lo, hi,
                     json.dumps([j for j, x in enumerate(filled) if not x])))
        found += bool(n)
        progress(i / len(artifacts) * 90)
    return found


def _open(path: Path) -> sqlite3.Connection:
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript("pragma journal_mode=off; pragma synchronous=off;" + SCHEMA)
    return con


# Health holds most of the rows by far, so those tables are read by two extra processes while the rest runs here
HEAVY = [["health_5", "health_9", "health_devices"], ["health_10", "health_286", "health_8", "health_7"]]
HEAVY_FROM = 60_000_000


def _worker(args: str):
    """Entry point of an extra process:  python -c "...engine._worker(json)"  """
    from types import SimpleNamespace

    from ..analysis.common import Ctx
    a = json.loads(args)
    case = SimpleNamespace(path=Path(a["case"]), decrypted_dir=Path(a["root"]), backup_dir=Path(a["backup"]) if a["backup"] else None, mvt_dir=Path(a["mvt"]),
                           meta={"timezone": a["tz"]})
    ctx = Ctx(case, None, lambda s: None)
    ctx.names = a["names"]
    load()
    con, work = _open(Path(a["out"])), Path(tempfile.mkdtemp(prefix="work-", dir=case.path))
    try:
        src = Source(ctx, con, list_files(ctx), work, {})
        _extract(ctx, con, src, [REGISTRY[k] for k in a["keys"]], lambda s: None, lambda p: None)
        con.commit()
        for c in src._dbs.values():
            c.close()
        con.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _start_workers(ctx, files, tmp: Path) -> list:
    if next((f.size for f in files if f.path == "Health/healthdb_secure.sqlite"), 0) < HEAVY_FROM:
        return []
    out = []
    for n, keys in enumerate(HEAVY):
        part = tmp.with_name(f"{tmp.name}.{n}")
        args = json.dumps({"case": str(ctx.case.path), "root": str(ctx.root), "backup": str(ctx.case.backup_dir or ""), "mvt": str(ctx.mvt), "tz": getattr(ctx.tz, "key", None),
                           "names": ctx.names, "keys": keys, "out": str(part)})
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
        code = "import sys; from iflab.artifacts.engine import _worker; _worker(sys.stdin.read())"
        p = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
        p.stdin.write(args.encode())
        p.stdin.close()
        out.append((p, keys, part))
    return out


def _merge(con, src, part: Path, keys):
    """Copy a worker's tables into the main results."""
    con.commit()
    con.execute("attach database ? as w", (str(part),))
    try:
        for name, ddl in con.execute("select name, sql from w.sqlite_master where type = 'table' and (name like 'a\\_%' escape '\\' or name like 's\\_%' escape '\\')").fetchall():
            con.execute(ddl)
            con.execute(f"insert into main.{name} select * from w.{name}")
        for ddl, in con.execute("select sql from w.sqlite_master where type = 'index' and name like 'ix\\_health%' escape '\\'").fetchall():
            con.execute(ddl)
        con.execute("insert into main.catalog select * from w.catalog")
        for r in con.execute("select * from w.sources").fetchall():
            con.execute("insert into main.sources values (?,?,?,?,?,?)", (*r[:5], (src.digests.get(r[1]) or ("",))[0]))
        con.commit()
    finally:
        con.execute("detach database w")


def run(ctx, digests: dict | None = None, note=lambda s: None, progress=lambda p: None) -> dict:
    """Run every extractor. digests: file_id -> (sha256, md5, type, ...) of the working copy, from custody."""
    load()
    dest = ctx.case.path / "artifacts.db"
    tmp = dest.with_name(f"artifacts.db.{os.getpid()}.{int(time.time() * 1000)}.tmp")
    con, files, t0 = _open(tmp), list_files(ctx), time.time()
    work = Path(tempfile.mkdtemp(prefix="work-", dir=ctx.case.path))
    src = Source(ctx, con, files, work, digests or {})
    workers = _start_workers(ctx, files, tmp)
    away = {k for _, keys, _ in workers for k in keys}
    try:
        _extract(ctx, con, src, [a for a in REGISTRY.values() if a.key not in away], note, progress)
        note("Indexing every file and database")
        index_files(src, con, _Clock(ctx))
        for p, keys, part in workers:
            note("Health & fitness: heart rate, energy, steps and distance")
            err = p.stderr.read()
            if p.wait() == 0:
                _merge(con, src, part, keys)
            else:                                             # fall back to doing it here
                ctx.log(f"   (extra process failed, continuing without it: {err.decode(errors='replace').strip()[-200:]})")
                _extract(ctx, con, src, [REGISTRY[k] for k in keys], note, lambda p: None)
        con.commit()
        con.execute("analyze")
        con.commit()
        found = con.execute("select count(*) from catalog where rows > 0").fetchone()[0]
    finally:
        for p, _, part in workers:
            if p.poll() is None:
                p.kill()
            part.unlink(missing_ok=True)
        for c in src._dbs.values():
            c.close()
        con.close()
        shutil.rmtree(work, ignore_errors=True)
    tmp.replace(dest)
    ctx.log(f"   artifacts: {found} of {len(REGISTRY)} extractors found data in {time.time() - t0:.0f}s")
    return {"found": found, "total": len(REGISTRY)}


def index_files(src: Source, con, clock):
    """One row per file in the backup: type (from its content), hashes, and table / record counts for databases."""
    rows = []
    for f in src.all:
        d = src.digests.get(f.fid) or ("", "", "")
        kind = d[2] or decode.magic(f.local, f.path)
        tables = records = None
        if kind == "SQLite database":
            try:
                c = src._dbs.get(f.fid) or open_ro(f.local)
                names = [r[0] for r in c.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%'")]
                tables, records = len(names), 0
                for t in names:
                    try:
                        records += c.execute(f"select count(*) from {quote(t)}").fetchone()[0]
                    except sqlite3.DatabaseError:
                        pass
                if f.fid not in src._dbs:
                    c.close()
            except sqlite3.DatabaseError:
                kind = "SQLite database (unreadable)"
        rows.append((f.fid, f.domain, f.path, f.app, f.size, clock(f.mtime, "unix"), kind, d[0], d[1], tables, records))
    con.executemany("insert into files values (?,?,?,?,?,?,?,?,?,?,?)", rows)


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
