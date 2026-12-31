"""Evidence & custody, global search, bookmarks, photos, people graph, connections, keychain,
notes & calendar, deleted-data recovery and the PDF report."""
import math
from pathlib import Path

from flask import Response, abort, flash, jsonify, redirect, render_template, request, send_file, url_for

from .. import bookmarks, custody, pipeline
from ..jobs import MANAGER, Job
from ..report import build_pdf
from .. import cases
from .app import app, busy_redirect, chart, esc_like, get_case, kv, need_db, paged

MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp",
        ".heic": "image/heic", ".mov": "video/quicktime", ".mp4": "video/mp4"}


@app.context_processor
def bookmark_helpers():
    cache = {}

    def marked(case, kind, ref):
        if case.id not in cache:
            cache[case.id] = bookmarks.keys(case)
        return (kind, str(ref)) in cache[case.id]
    return {"marked": marked, "BOOKMARK_TAGS": bookmarks.TAGS}


# ------------------------------------------------------------------ evidence & custody
EVIDENCE_FILES = {"hashes.csv": "text/csv", "working-copy.csv": "text/csv", "results.csv": "text/csv", "custody.jsonl": "application/json", "audit.jsonl": "application/json",
                  "evidence.json": "application/json", "verify.json": "application/json"}


@app.route("/case/<cid>/evidence")
def case_evidence(cid):
    c = get_case(cid)
    ev = custody.evidence_summary(c)
    vp = c.path / "evidence" / "verify.json"
    import json
    return render_template("case/evidence.html", case=c, ev=ev,
                           verify=json.loads(vp.read_text()) if vp.exists() else None,
                           custody_log=custody.custody_log(c), audit=list(reversed(custody.audit_log(c, 500))),
                           custody_ok=custody.verify_chain(c.path / "evidence" / "custody.jsonl"),
                           audit_ok=custody.verify_chain(c.path / "evidence" / "audit.jsonl"),
                           jobs=MANAGER.for_case(cid))


@app.post("/case/<cid>/evidence/hash")
def case_evidence_hash(cid):
    c = get_case(cid)
    if not c.backup_dir:
        abort(409, "No backup in this case.")
    job = MANAGER.start(Job(f"Hash evidence - {c.meta.get('name')}", c.id, pipeline.HASH_STEPS),
                        lambda j: pipeline.hash_job(j, c))
    return redirect(url_for("job_page", job_id=job.id))


@app.post("/case/<cid>/evidence/verify")
def case_evidence_verify(cid):
    c = get_case(cid)
    job = MANAGER.start(Job(f"Verify evidence - {c.meta.get('name')}", c.id, pipeline.VERIFY_STEPS),
                        lambda j: pipeline.verify_job(j, c))
    return redirect(url_for("job_page", job_id=job.id))


@app.post("/case/<cid>/evidence/note")
def case_custody_note(cid):
    c = get_case(cid)
    text = request.form.get("note", "").strip()
    if text:
        custody.custody(c, request.form.get("action", "note")[:40] or "note", text[:2000])
    return redirect(url_for("case_evidence", cid=cid))


@app.route("/case/<cid>/evidence/<name>")
def case_evidence_file(cid, name):
    c = get_case(cid)
    if name not in EVIDENCE_FILES:
        abort(404)
    p = c.path / "evidence" / name
    if not p.exists():
        abort(404)
    return send_file(p.resolve(), mimetype=EVIDENCE_FILES[name], as_attachment=True, download_name=f"{cid}-{name}")


# ------------------------------------------------------------------ search
SEARCH = [  # group, table, columns searched, select, order, link builder
    ("Timeline events", "events", ["event", "detail", "app", "source"], "ts, source, app, event, detail", "ts desc"),
    ("Messages", "messages", ["text", "handle", "chat"], "id, ts, chat, handle, from_me, text", "ts desc"),
    ("Calls", "calls", ["number"], "ts, number, duration", "ts desc"),
    ("Contacts", "contacts", ["name", "org", "phones", "emails"], "id, name, org, phones, emails", "name"),
    ("People", "people", ["name", "identifiers"], "key, name, total, last", "total desc"),
    ("Notes", "notes", ["title", "body", "folder"], "id, ts, title, folder, substr(body,1,300) body", "ts desc"),
    ("Calendar", "calendar", ["title", "location", "calendar"], "ts, title, location, calendar", "ts desc"),
    ("Photos", "photos", ["filename", "original_name", "source"], "id, ts, media, filename, original_name, thumb_id",
     "ts desc"),
    ("Web history", "web_history", ["url"], "ts, url, source", "ts desc"),
    ("Files", "files", ["path", "app"], "file_id, ts, app, path, size", "ts desc"),
    ("Apps", "apps", ["name", "bundle", "developer"], "bundle, name, version, first_seen", "name"),
    ("Wi-Fi", "wifi", ["ssid"], "ssid, status, added, joined_user", "added desc"),
    ("Bluetooth", "bluetooth", ["name", "address"], "name, kind, last_seen", "last_seen desc"),
    ("Accounts", "accounts", ["type", "username", "description"], "type, username, created", "created"),
    ("Keychain", "keychain", ["service", "account", "agrp", "label", "server"], "kind, agrp, service, account, server",
     "agrp"),
    ("Deleted data (carved)", "recovered", ["text"], "label, path, region, page, kind, text", "label"),
]


@app.route("/case/<cid>/search")
def case_search(cid):
    c = get_case(cid)
    con = need_db(c)
    q = request.args.get("q", "").strip()
    only = request.args.get("in", "")
    groups = []
    if len(q) >= 2:
        like = "%" + esc_like(q) + "%"
        for name, table, cols, sel, order in SEARCH:
            if only and only != table:
                continue
            where = " or ".join(f"{col} like ? escape '\\'" for col in cols)
            n = con.execute(f"select count(*) from {table} where {where}", [like] * len(cols)).fetchone()[0]
            if n:
                rows = con.execute(f"select {sel} from {table} where {where} order by {order} limit ?",
                                   [like] * len(cols) + [200 if only else 25]).fetchall()
                groups.append((name, table, n, rows))
    from .artifacts import search_artifacts
    more = search_artifacts(c, q) if len(q) >= 2 and not only else []
    return render_template("case/search.html", case=c, more=more, q=q, only=only, groups=groups,
                           total=sum(g[2] for g in groups))


# ------------------------------------------------------------------ bookmarks
@app.post("/case/<cid>/bookmark")
def case_bookmark(cid):
    c = get_case(cid)
    f = request.form
    on = bookmarks.toggle(c, f.get("kind", "item")[:20], f.get("ref", "")[:500], f.get("title", ""),
                          f.get("ts", "")[:30], f.get("link", "") if f.get("link", "").startswith("/case/") else "",
                          f.get("tag") or "Of interest")
    custody.audit(c, "bookmark " + ("added" if on else "removed"), f"{f.get('kind')} {f.get('title', '')[:120]}")
    nxt = f.get("next", "")
    return redirect(nxt if nxt.startswith(f"/case/{cid}/") else url_for("case_bookmarks", cid=cid))


@app.route("/case/<cid>/bookmarks")
def case_bookmarks(cid):
    c = get_case(cid)
    tag = request.args.get("tag", "")
    return render_template("case/bookmarks.html", case=c, items=bookmarks.all(c, tag), tag=tag)


@app.post("/case/<cid>/bookmarks/<int:bid>")
def case_bookmark_edit(cid, bid):
    c = get_case(cid)
    if request.form.get("delete"):
        bookmarks.delete(c, bid)
    else:
        bookmarks.update(c, bid, request.form.get("tag", ""), request.form.get("note", ""))
    return redirect(url_for("case_bookmarks", cid=cid, tag=request.args.get("tag", "")))


# ------------------------------------------------------------------ photos
@app.route("/case/<cid>/photos")
def case_photos(cid):
    c = get_case(cid)
    con = need_db(c)
    f = {k: request.args.get(k, "").strip() for k in ("media", "filter", "day", "source", "q")}
    where, params = [], []
    if f["media"]:
        where.append("media = ?")
        params.append(f["media"])
    flt = {"gps": "lat is not null", "deleted": "trashed = 1", "hidden": "hidden = 1", "favorite": "favorite = 1",
           "missing": "file_id = ''", "shared": "shares > 0"}
    if f["filter"] in flt:
        where.append(flt[f["filter"]])
    if f["day"]:
        where.append("day = ?")
        params.append(f["day"])
    if f["source"]:
        where.append("source = ?")
        params.append(f["source"])
    if f["q"]:
        where.append("(filename like ? escape '\\' or original_name like ? escape '\\')")
        params += ["%" + esc_like(f['q']) + "%"] * 2
    rows, pg = paged(con, "*", "from photos", where, params, "ts desc")
    stats = con.execute("""select count(*) n, sum(media='photo') photos, sum(media='video') videos,
                           sum(media='screenshot') shots, sum(lat is not null) gps, sum(trashed) trashed,
                           sum(hidden) hidden, sum(file_id='') missing from photos""").fetchone()
    months = con.execute("select substr(day,1,7) m, count(*) n from photos where day != '' group by m order by m").fetchall()
    sources = con.execute("select source, count(*) n from photos where source != '' group by source order by n desc").fetchall()
    return render_template("case/photos.html", case=c, rows=rows, pg=pg, f=f, stats=stats, sources=sources,
                           month_chart=chart([m["m"] for m in months[-36:]], [m["n"] for m in months[-36:]], "items"))


def _photo(con, pid):
    return con.execute("select * from photos where id=?", (pid,)).fetchone() or abort(404)


@app.route("/case/<cid>/photo/<int:pid>")
def case_photo(cid, pid):
    c = get_case(cid)
    con = need_db(c)
    p = _photo(con, pid)
    prev = con.execute("select id from photos where ts > ? order by ts limit 1", (p["ts"],)).fetchone()
    nxt = con.execute("select id from photos where ts < ? order by ts desc limit 1", (p["ts"],)).fetchone()
    near = []
    if p["lat"] is not None:
        near = con.execute("""select id, ts, thumb_id from photos where lat between ? and ? and lon between ? and ?
                              and id != ? order by abs(julianday(ts) - julianday(?)) limit 12""",
                           (p["lat"] - .002, p["lat"] + .002, p["lon"] - .002, p["lon"] + .002, pid, p["ts"])).fetchall()
    return render_template("case/photo.html", case=c, p=p, prev=prev, nxt=nxt, near=near)


def _photo_file(c, fid: str) -> Path:
    if not fid or not c.decrypted_dir or len(fid) != 40 or not all(ch in "0123456789abcdef" for ch in fid):
        abort(404)
    p = c.decrypted_dir / fid[:2] / fid
    if not p.exists():
        abort(404)
    return p.resolve()


@app.route("/case/<cid>/photo/<int:pid>/thumb")
def photo_thumb(cid, pid):
    c = get_case(cid)
    p = _photo(need_db(c), pid)
    resp = send_file(_photo_file(c, p["thumb_id"]), mimetype="image/jpeg", max_age=3600)
    return resp


@app.route("/case/<cid>/photo/<int:pid>/file")
def photo_original(cid, pid):
    c = get_case(cid)
    p = _photo(need_db(c), pid)
    ext = Path(p["filename"]).suffix.lower()
    inline = ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp4", ".mov") and not request.args.get("download")
    return send_file(_photo_file(c, p["file_id"]), mimetype=MIME.get(ext, "application/octet-stream"),
                     as_attachment=not inline, download_name=p["original_name"] or p["filename"])


@app.route("/case/<cid>/api/photos")
def api_photos(cid):
    c = get_case(cid)
    con = need_db(c)
    out = [[r["id"], r["lat"], r["lon"], r["ts"], r["media"],
            url_for("photo_thumb", cid=cid, pid=r["id"]) if r["thumb_id"] else "",
            url_for("case_photo", cid=cid, pid=r["id"])]
           for r in con.execute("select id, lat, lon, ts, media, thumb_id from photos where lat is not null order by ts")]
    return jsonify({"photos": out})


# ------------------------------------------------------------------ people / contacts graph
def _graph(people: list, size: int = 760) -> dict:
    """Radial layout: you in the centre, the top people around you; closer + bigger = more contact."""
    if not people:
        return {"nodes": [], "size": size}
    cx = cy = size / 2
    mx = max(p["total"] for p in people) or 1
    nodes = []
    for i, p in enumerate(people):
        a = 2 * math.pi * i / len(people) - math.pi / 2
        w = p["total"] / mx
        r = size * (0.44 - 0.22 * w)
        kinds = {"calls": p["calls"], "sms": p["sms_in"] + p["sms_out"], "apps": p["app_in"] + p["app_out"]}
        main = max(kinds, key=kinds.get)
        nodes.append({"x": cx + r * math.cos(a), "y": cy + r * math.sin(a), "r": 5 + 13 * math.sqrt(w),
                      "edge": 1 + 7 * w, "name": p["name"], "key": p["key"], "total": p["total"],
                      "color": {"calls": "var(--series-1)", "sms": "var(--series-2)", "apps": "var(--series-3)"}[main],
                      "anchor": "start" if math.cos(a) >= 0 else "end",
                      "lx": cx + (r + 16 + 13 * math.sqrt(w)) * math.cos(a), "ly": cy + (r + 16) * math.sin(a) + 4})
    return {"nodes": nodes, "size": size, "cx": cx, "cy": cy}


@app.route("/case/<cid>/people")
def case_people(cid):
    c = get_case(cid)
    con = need_db(c)
    n = min(max(request.args.get("n", 30, type=int), 5), 80)
    top = con.execute("select * from people order by total desc limit ?", (n,)).fetchall()
    rows, pg = paged(con, "*", "from people", [], [], "total desc")
    return render_template("case/people.html", case=c, graph=_graph(top), rows=rows, pg=pg, n=n,
                           contacts=con.execute("select count(*) from contacts").fetchone()[0],
                           unknown=con.execute("select count(*) from people where is_contact=0").fetchone()[0])


@app.route("/case/<cid>/person/<path:key>")
def case_person(cid, key):
    c = get_case(cid)
    con = need_db(c)
    p = con.execute("select * from people where key=?", (key,)).fetchone() or abort(404)
    ids = [i for i in (p["identifiers"] or "").split(", ") if i]
    ph = ",".join("?" * len(ids)) or "''"
    contact = None
    if key.startswith("c:"):
        contact = con.execute("select * from contacts where id=?", (key[2:],)).fetchone()
    return render_template(
        "case/person.html", case=c, p=p, contact=contact,
        points=con.execute("select * from contact_points where contact_id=?", (key[2:],)).fetchall() if contact else [],
        calls=con.execute(f"select * from calls where number in ({ph}) order by ts desc limit 500", ids).fetchall(),
        msgs=con.execute(f"select * from messages where handle in ({ph}) order by ts desc limit 500", ids).fetchall(),
        inter=con.execute(f"select * from interactions where target in ({ph}) order by ts desc limit 500", ids).fetchall())


# ------------------------------------------------------------------ connections, accounts, keychain
@app.route("/case/<cid>/connections")
def case_connections(cid):
    c = get_case(cid)
    con = need_db(c)
    return render_template("case/connections.html", case=c,
                           wifi=con.execute("select * from wifi order by coalesce(nullif(joined_user,''), nullif(last_associated,''), added) desc").fetchall(),
                           bt=con.execute("select * from bluetooth order by coalesce(nullif(last_connected,''), last_seen) desc").fetchall(),
                           accounts=con.execute("select * from accounts order by created desc").fetchall())


@app.route("/case/<cid>/keychain")
def case_keychain(cid):
    c = get_case(cid)
    con = need_db(c)
    f = {k: request.args.get(k, "").strip() for k in ("kind", "q", "status")}
    where, params = [], []
    if f["kind"]:
        where.append("kind = ?")
        params.append(f["kind"])
    if f["status"] == "ok":
        where.append("status = 'ok'")
    elif f["status"] == "locked":
        where.append("status != 'ok'")
    if f["q"]:
        where.append("(service like ? escape '\\' or account like ? escape '\\' or agrp like ? escape '\\' or server like ? escape '\\' or label like ? escape '\\')")
        params += ["%" + esc_like(f['q']) + "%"] * 5
    rows, pg = paged(con, "rowid id, *", "from keychain", where, params, "status != 'ok', agrp, service")
    groups = con.execute("""select agrp, count(*) n from keychain where status='ok' group by agrp
                            order by n desc limit 20""").fetchall()
    return render_template("case/keychain.html", case=c, rows=rows, pg=pg, f=f, info=kv(con, "keychain"),
                           groups=groups, kinds=[r[0] for r in con.execute("select distinct kind from keychain")])


@app.post("/case/<cid>/keychain/decrypt")
def case_keychain_decrypt(cid):
    c = get_case(cid)
    pw = request.form.get("password", "")
    if not pw:
        abort(400, "Enter the backup password.")
    store = bool(request.form.get("store_secrets"))
    job = MANAGER.start(Job(f"Keychain - {c.meta.get('name')}", c.id, pipeline.KEYCHAIN_STEPS),
                        lambda j: pipeline.keychain_job(j, c, pw, store))
    return redirect(url_for("job_page", job_id=job.id))


@app.post("/case/<cid>/keychain/forget")
def case_keychain_forget(cid):
    c = get_case(cid)
    if request.form.get("confirm") != "DELETE":
        abort(400, "Type DELETE to confirm.")
    refused = busy_redirect(c, url_for("case_keychain", cid=cid))
    if refused:
        return refused
    try:
        cases.delete_component(c, "keychain")
    except ValueError as e:
        flash(str(e), "err")
        return redirect(url_for("case_keychain", cid=cid))
    job = MANAGER.start(Job(f"Re-analyze - {c.meta.get('name')}", c.id, pipeline.ANALYZE_STEPS),
                        lambda j: pipeline.reanalyze(j, c))
    return redirect(url_for("job_page", job_id=job.id))


# ------------------------------------------------------------------ notes, calendar, voicemail
@app.route("/case/<cid>/notes")
def case_notes(cid):
    c = get_case(cid)
    con = need_db(c)
    tab = request.args.get("tab", "notes")
    nid = request.args.get("note", type=int)
    return render_template("case/notes.html", case=c, tab=tab,
                           notes=con.execute("select * from notes order by modified desc").fetchall(),
                           note=con.execute("select * from notes where id=?", (nid,)).fetchone() if nid else None,
                           cal=con.execute("select * from calendar order by ts desc").fetchall(),
                           vm=con.execute("select * from voicemail order by ts desc").fetchall())


# ------------------------------------------------------------------ deleted-data recovery
@app.route("/case/<cid>/recovered")
def case_recovered(cid):
    c = get_case(cid)
    con = need_db(c)
    f = {k: request.args.get(k, "").strip() for k in ("db", "kind", "region", "q")}
    where, params = [], []
    for k, col in (("db", "path"), ("kind", "kind"), ("region", "region")):
        if f[k]:
            where.append(f"{col} = ?")
            params.append(f[k])
    if f["q"]:
        where.append("text like ? escape '\\'")
        params.append("%" + esc_like(f['q']) + "%")
    rows, pg = paged(con, "*", "from recovered", where, params, "label, page, offset")
    return render_template("case/recovered.html", case=c, rows=rows, pg=pg, f=f, rk=kv(con, "recovery"),
                           dbs=con.execute("select * from recovered_dbs order by strings desc").fetchall(),
                           kinds=con.execute("select kind, count(*) n from recovered group by kind order by n desc").fetchall())


# ------------------------------------------------------------------ PDF report
@app.route("/case/<cid>/report.pdf")
def case_report_pdf(cid):
    c = get_case(cid)
    need_db(c)
    p = c.path / "report.pdf"
    if not p.exists():                 # building writes a custody entry, so it needs the POST button
        flash("The PDF report hasn't been built yet - use “Rebuild & download” to create it.", "info")
        return redirect(url_for("case_report_page", cid=cid))
    return send_file(p.resolve(), mimetype="application/pdf", as_attachment=bool(request.args.get("download")),
                     download_name=f"{cid}-report.pdf")


@app.post("/case/<cid>/report.pdf/build")
def case_report_pdf_build(cid):
    """Rebuilding writes a custody entry, so it is a POST (a GET could be triggered by another website)."""
    c = get_case(cid)
    need_db(c)
    p = build_pdf(c)
    custody.custody(c, "report built", f"{p.name} SHA-256 {custody.sha256_file(p)}")
    return send_file(p.resolve(), mimetype="application/pdf", as_attachment=bool(request.form.get("download")),
                     download_name=f"{cid}-report.pdf")


@app.route("/case/<cid>/export/bookmarks.csv")
def case_bookmarks_csv(cid):
    import csv
    import io
    c = get_case(cid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "kind", "ref", "title", "ts", "tag", "note", "created", "link"])
    for b in bookmarks.all(c):
        w.writerow([b["id"], b["kind"], b["ref"], b["title"], b["ts"], b["tag"], b["note"], b["created"], b["link"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={cid}-bookmarks.csv"})
