"""One ZIP with every result: a CSV per table, the reports, the hash lists and SHA256SUMS.txt to check the lot."""
import csv
import hashlib
import io
import json
import sqlite3
import time
import zipfile

from . import APP_NAME, __version__, custody

README = """{app} {version} - export of case "{name}" ({id})
Made {when}

artifacts/     one CSV per artifact, sorted into categories. The last column is the source file on the phone.
tables/        the analysis tables behind the app's pages (timeline, daily summary, people...)
evidence/      SHA-256 lists of the original acquisition, the working copy and the results, and the chain of custody
report.html    report.pdf
SHA256SUMS.txt SHA-256 of every file in this archive:  shasum -a 256 -c SHA256SUMS.txt

Times are in the phone's time zone ({tz}). A CSV that starts with "=" or "+" in a cell is data from the phone:
the cell is prefixed with an apostrophe so spreadsheet programs don't run it as a formula.
"""


def safe(v):
    """Spreadsheet programs run cells that start with these characters as formulas."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") and not v[1:].replace(".", "", 1).replace(" ", "").isdigit():
        return "'" + v
    return v


class _Out:
    def __init__(self, z):
        self.z, self.sums, self.n = z, [], 0

    def write(self, name: str, chunks):
        h = hashlib.sha256()
        with self.z.open(name, "w", force_zip64=True) as f:
            for c in chunks:
                h.update(c)
                f.write(c)
        self.sums.append(f"{h.hexdigest()}  {name}\n")
        self.n += 1


def rows_csv(head, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    yield "\ufeff".encode()                                # lets Excel recognise UTF-8
    for i, r in enumerate(rows):
        w.writerow([safe(v) for v in r])
        if i % 2000 == 1999:
            yield buf.getvalue().encode("utf-8", "replace")
            buf.seek(0)
            buf.truncate()
    yield buf.getvalue().encode("utf-8", "replace")


def artifact_rows(con, key: str, cols: list, where: str = "", params=()):
    """(header, row iterator) of one artifact with its source path."""
    has = con.execute("select 1 from sqlite_master where name = ?", (f"s_{key}",)).fetchone()
    q = f"""select {', '.join(f'a.c{i}' for i in range(len(cols)))}, f.domain || '/' || f.path from a_{key} a
            left join s_{key} s on s.id = a.src left join files f on f.file_id = s.file_id {where}""" if has else ""
    return [c for c, _ in cols] + ["Source file"], con.execute(q, params) if q else iter(())


def build(case, log=print, progress=lambda p: None) -> dict:
    d = case.path / "exports"
    d.mkdir(exist_ok=True)
    name = f"{case.id}-export-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    tmp, tables = d / (name + ".part"), 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=4) as z:
        out = _Out(z)
        db = case.path / "artifacts.db"
        if db.exists():
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            cat = con.execute("select key, category, name, columns from catalog where rows > 0 order by category, name").fetchall()
            for i, (key, category, title, cols) in enumerate(cat):
                head, rows = artifact_rows(con, key, json.loads(cols))
                clean = "".join(c if c.isalnum() or c in " -()" else "_" for c in title)
                out.write(f"artifacts/{category.replace('&', 'and')}/{clean}.csv", rows_csv(head, rows))
                tables += 1
                progress(i / len(cat) * 80)
            con.close()
        con = sqlite3.connect(f"file:{case.db_path}?mode=ro", uri=True)
        for t, in con.execute("select name from sqlite_master where type = 'table' order by 1").fetchall():
            if con.execute(f"select 1 from {t} limit 1").fetchone():
                cur = con.execute(f"select * from {t}")
                out.write(f"tables/{t}.csv", rows_csv([c[0] for c in cur.description], cur))
                tables += 1
        con.close()
        progress(92)
        for rel in ("report.html", "report.pdf", "evidence/hashes.csv", "evidence/working-copy.csv", "evidence/results.csv", "evidence/evidence.json",
                    "evidence/custody.jsonl"):
            p = case.path / rel
            if p.exists():
                out.write(rel, iter(lambda f=open(p, "rb"): f.read(1 << 20), b""))
        out.write("README.txt", [README.format(app=APP_NAME, version=__version__, name=case.meta.get("name"), id=case.id,
                                               when=time.strftime("%Y-%m-%d %H:%M %z"), tz=case.meta.get("timezone") or "this computer's").encode()])
        z.writestr("SHA256SUMS.txt", "".join(out.sums))
    dest = d / name
    tmp.replace(dest)
    digest = custody.sha256_file(dest)
    (d / (name + ".sha256")).write_text(f"{digest}  {name}\n")
    log(f"   {tables} tables written to {name}")
    return {"name": name, "tables": tables, "files": out.n, "bytes": dest.stat().st_size, "sha256": digest}
