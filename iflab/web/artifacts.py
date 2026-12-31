"""Pages for the artifact engine: catalogue, one table per artifact, the database explorer and the file viewer."""
import json
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from flask import Response, abort, g, redirect, render_template, request, send_file, url_for

from .. import custody, pipeline
from ..artifacts import decode
from ..artifacts.engine import CATEGORIES, quote
from ..export import artifact_rows, rows_csv
from ..jobs import MANAGER, Job
from .app import app, esc_like, get_case, need_db

PAGE = 100
KEY_RE, FID_RE, DATE_RE = re.compile(r"[a-z0-9_]{2,40}"), re.compile(r"[0-9a-f]{40}"), re.compile(r"\d{4}-\d{2}-\d{2}")


def art_db(c, required=True):
    p = c.path / "artifacts.db"
    if not p.exists():
        if required:
            abort(Response(render_template("case/artifacts_missing.html", case=c), 409))
        return None
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    g.setdefault("dbs", []).append(con)
    return con


@app.route("/case/<cid>/artifacts")
def case_artifacts(cid):
    c = get_case(cid)
    rows = art_db(c).execute("select * from catalog order by name").fetchall()
    groups = [(cat, [r for r in rows if r["category"] == cat and r["rows"]]) for cat in CATEGORIES]
    return render_template("case/artifacts.html", case=c, groups=[x for x in groups if x[1]], total=sum(r["rows"] for r in rows),
                           found=sum(1 for r in rows if r["rows"]), absent=[r for r in rows if not r["rows"] and r["status"] != "error"],
                           errors=[r for r in rows if r["status"] == "error"])


@app.route("/case/<cid>/artifacts/<key>")
def case_artifact(cid, key):
    c = get_case(cid)
    if not KEY_RE.fullmatch(key):
        abort(404)
    con = art_db(c)
    a = con.execute("select * from catalog where key = ?", (key,)).fetchone() or abort(404)
    cols, empty = json.loads(a["columns"]), set(json.loads(a["empty"] or "[]"))
    q, frm, to = (request.args.get(k, "").strip() for k in ("q", "from", "to"))
    tcol = next((i for i, (_, k) in enumerate(cols) if k.startswith("t:")), None)
    where, params = [], []
    if q:
        where.append("(" + " or ".join(f"c{i} like ? escape '\\'" for i in range(len(cols))) + ")")
        params += ["%" + esc_like(q) + "%"] * len(cols)
    if tcol is not None:
        if DATE_RE.fullmatch(frm):
            where.append(f"c{tcol} >= ?")
            params.append(frm)
        if DATE_RE.fullmatch(to):
            where.append(f"c{tcol} != '' and c{tcol} <= ?")
            params.append(to + " 99")
    w = " where " + " and ".join(where) if where else ""
    if request.args.get("format") == "csv":
        w2 = re.sub(r"\bc(\d+)\b", r"a.c\1", w)
        head, rows = artifact_rows(con, key, cols, w2, params)
        g.dbs.remove(con)                                    # the response reads from it after this function returns
        return Response(rows_csv(head, rows), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename={cid}-{key}.csv"})
    sort = request.args.get("sort", type=int)
    desc = request.args.get("dir", "desc") == "desc"
    order = f"c{sort} {'desc' if desc else 'asc'}" if sort is not None and 0 <= sort < len(cols) else \
        f"c{tcol} desc" if tcol is not None else "rowid"
    rows, total = [], 0
    if a["rows"]:
        total = con.execute(f"select count(*) from a_{key}{w}", params).fetchone()[0]
        page = min(max(1, request.args.get("page", 1, type=int)), max(1, -(-total // PAGE)))
        rows = con.execute(f"select rowid, * from a_{key}{w} order by {order}, rowid limit ? offset ?", params + [PAGE, (page - 1) * PAGE]).fetchall()
    else:
        page = 1
    src = {r[0]: r[1] for r in con.execute(f"select id, file_id from s_{key}")} if a["rows"] else {}
    return render_template("case/artifact.html", case=c, a=a, cols=[(i, n, k) for i, (n, k) in enumerate(cols) if i not in empty], hidden=[cols[i][0] for i in sorted(empty)],
                           rows=rows, src=src, pg={"page": page, "pages": max(1, -(-total // PAGE)), "total": total}, f={"q": q, "from": frm, "to": to}, dated=tcol is not None,
                           sort=sort if sort is not None else tcol, desc=desc,
                           sources=con.execute("select * from sources where key = ? order by rows desc limit 200", (key,)).fetchall(),
                           n_sources=con.execute("select count(*) from sources where key = ?", (key,)).fetchone()[0])


# ------------------------------------------------------------------ databases and files
def staged(c, fid: str) -> Path:
    """The working-copy file, or - for a database with a write-ahead log - a temporary clone with the log beside it."""
    if not FID_RE.fullmatch(fid) or not c.decrypted_dir:
        abort(404)
    p = c.decrypted_dir / fid[:2] / fid
    if not p.is_file():
        abort(404)
    return p


def open_source(c, con, row):
    p = staged(c, row["file_id"])
    wal = con.execute("select file_id, bytes from files where domain = ? and path = ?", (row["domain"], row["path"] + "-wal")).fetchone()
    if wal and wal["bytes"] > 32:
        d = Path(tempfile.mkdtemp())
        decode.clone(p, d / "db")
        decode.clone(staged(c, wal["file_id"]), d / "db-wal")
        g.setdefault("tmp", []).append(d)
        db = sqlite3.connect(d / "db", check_same_thread=False)
    else:
        db = sqlite3.connect(f"file:{p}?mode=ro&immutable=1", uri=True, check_same_thread=False)
    db.text_factory = lambda b: b.decode("utf-8", "replace")
    g.setdefault("dbs", []).append(db)
    return db


@app.teardown_request
def drop_clones(exc=None):
    for d in g.pop("tmp", []):
        shutil.rmtree(d, ignore_errors=True)


@app.route("/case/<cid>/databases")
def case_databases(cid):
    c = get_case(cid)
    con = art_db(c)
    q = request.args.get("q", "").strip()
    like = "%" + esc_like(q) + "%"
    rows = con.execute("""select * from files where type like 'SQLite%' and (path like ? escape '\\' or app like ? escape '\\')
                          order by records desc""", (like, like)).fetchall()
    return render_template("case/databases.html", case=c, rows=rows, q=q)


def _file(c, fid):
    if not FID_RE.fullmatch(fid):
        abort(404)
    con = art_db(c)
    return con, con.execute("select * from files where file_id = ?", (fid,)).fetchone() or abort(404)


@app.route("/case/<cid>/view/<fid>")
def case_view(cid, fid):
    """Show any file: databases by table, settings as key / value, text, images; everything else as a hex preview."""
    c = get_case(cid)
    con, row = _file(c, fid)
    used = con.execute("select s.key, k.name, s.rows from sources s join catalog k on k.key = s.key where s.file_id = ? order by s.rows desc", (fid,)).fetchall()
    ctx = {"case": c, "f": row, "used": used, "kind": "", "tables": [], "cells": [], "cols": []}
    if row["type"].startswith("SQLite"):
        db = open_source(c, con, row)
        try:
            names = [r[0] for r in db.execute("select name from sqlite_master where type in ('table', 'view') and name not like 'sqlite_%' order by 1")]
            counts = {}
            for n in names:
                try:
                    counts[n] = db.execute(f"select count(*) from {quote(n)}").fetchone()[0]
                except sqlite3.DatabaseError:
                    counts[n] = None
            t = request.args.get("table") or next(iter(sorted(names, key=lambda n: -(counts[n] or 0))), "")
            ctx.update(kind="db", tables=sorted(counts.items(), key=lambda x: -(x[1] or 0)), table=t)
            if t:
                if t not in counts:
                    abort(404)
                total = counts[t] or 0
                page = min(max(1, request.args.get("page", 1, type=int)), max(1, -(-total // PAGE)))
                cur = db.execute(f"select * from {quote(t)} limit ? offset ?", (PAGE, (page - 1) * PAGE))
                cols = [d[0] for d in cur.description]
                ctx.update(cols=cols, cells=[[cell(c, n, v) for n, v in zip(cols, r)] for r in cur],
                           pg={"page": page, "pages": max(1, -(-total // PAGE)), "total": total})
        except sqlite3.DatabaseError as e:
            ctx.update(kind="text", text=f"This database can't be read: {e}")
        return render_template("case/view.html", **ctx)
    p = staged(c, fid)
    data = p.read_bytes() if row["bytes"] < 20_000_000 else p.open("rb").read(200_000)
    pl = decode.plist(data) if row["type"] == "Property list" else None
    if pl is not None or row["type"] == "JSON":
        try:
            v = decode.simplify(pl) if pl is not None else json.loads(data)
            pairs = [(k, json.dumps(x, ensure_ascii=False) if isinstance(x, (dict, list)) else x) for k, x in decode.flatten(v)]
            return render_template("case/view.html", **{**ctx, "kind": "pairs", "pairs": pairs[:5000], "more": len(pairs) > 5000})
        except ValueError:
            pass
    if row["type"].endswith("image") and row["type"] != "ATX texture":
        return render_template("case/view.html", **{**ctx, "kind": "image"})
    if row["type"] in ("Text", "XML", "HTML", "JSON"):
        return render_template("case/view.html", **{**ctx, "kind": "text", "text": data[:200_000].decode("utf-8", "replace")})
    dump = "\n".join(f"{i:08x}  {data[i:i + 16].hex(' '):<47}  {''.join(chr(b) if 32 <= b < 127 else '.' for b in data[i:i + 16])}" for i in range(0, min(len(data), 4096), 16))
    return render_template("case/view.html", **{**ctx, "kind": "text", "text": dump, "hex": True})


TIME_COL = re.compile(r"(date|time|stamp|created|modified|updated|seen|expires|_at$|ts$)", re.I)


def cell(c, name, v) -> tuple[str, str]:
    """(text, explanation) - numbers in columns named like times also get the date they stand for."""
    if v is None:
        return "", ""
    if isinstance(v, bytes):
        return decode.blob_text(v)[:3000], ""
    if isinstance(v, (int, float)) and TIME_COL.search(name) and v > 1e8:
        from ..analysis.common import Ctx
        ctx = g.get("clock") or g.setdefault("clock", Ctx(c, None, None))
        if 3e8 < v < 9.46e8:
            return str(v), ctx.local(v, "apple")[0]
        return str(v), ctx.local(v / 1e6 - 11644473600)[0] if 1.2e16 < v < 1.5e16 else ctx.local(v)[0]
    return str(v)[:3000], ""


@app.route("/case/<cid>/view/<fid>/image")
def case_view_image(cid, fid):
    c = get_case(cid)
    _, row = _file(c, fid)
    mime = {"JPEG image": "image/jpeg", "PNG image": "image/png", "GIF image": "image/gif", "WebP image": "image/webp", "HEIC image": "image/heic",
            "HEIF image": "image/heif", "AVIF image": "image/avif"}.get(row["type"]) or abort(404)
    return send_file(staged(c, fid).resolve(), mimetype=mime)


# ------------------------------------------------------------------ search and export
def search_artifacts(c, q: str, limit: int = 8) -> list:
    """[(catalog row, matches, first rows)] over every artifact that is worth searching."""
    con = art_db(c, required=False)
    if con is None:
        return []
    out, like = [], "%" + esc_like(q) + "%"
    for a in con.execute("select * from catalog where rows > 0 and search = 1 order by category, name").fetchall():
        cols = json.loads(a["columns"])
        w = " or ".join(f"c{i} like ? escape '\\'" for i in range(len(cols)))
        n = con.execute(f"select count(*) from a_{a['key']} where {w}", [like] * len(cols)).fetchone()[0]
        if n:
            rows = con.execute(f"select * from a_{a['key']} where {w} limit ?", [like] * len(cols) + [limit]).fetchall()
            needle = q.lower()
            hits = [[(cols[i][0], str(r[i])) for i in range(len(cols)) if r[i] not in (None, "") and
                     (cols[i][1].startswith("t:") or needle in str(r[i]).lower() or i < 3)][:6] for r in rows]
            out.append((a, n, hits))
    return out


@app.post("/case/<cid>/export")
def case_export_all(cid):
    c = get_case(cid)
    need_db(c)
    job = MANAGER.start(Job(f"Export {c.meta.get('name')}", c.id, pipeline.EXPORT_STEPS), lambda j: pipeline.export_all(j, c))
    return redirect(url_for("job_page", job_id=job.id))


@app.route("/case/<cid>/exports/<name>")
def case_export_file(cid, name):
    c = get_case(cid)
    if not re.fullmatch(r"[\w.-]+-export-[\d-]+\.zip", name):
        abort(404)
    p = c.path / "exports" / name
    if not p.is_file():
        abort(404)
    custody.audit(c, "export downloaded", name)
    return send_file(p.resolve(), as_attachment=True, download_name=name)


def exports(c) -> list:
    d = c.path / "exports"
    out = []
    for p in sorted(d.glob("*.zip"), reverse=True) if d.exists() else []:
        s = p.with_name(p.name + ".sha256")
        out.append({"name": p.name, "bytes": p.stat().st_size, "sha256": s.read_text().split()[0] if s.exists() else ""})
    return out
