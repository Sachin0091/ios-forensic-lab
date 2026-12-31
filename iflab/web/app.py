"""Flask GUI. Listens on 127.0.0.1 only, with CSRF tokens and a Host-header check
(protects against other websites in your browser poking the local server)."""
import csv
import hmac
import io
import json
import re
import secrets
from datetime import date, timedelta
from pathlib import Path

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, send_file,
                   session, url_for)

from .. import APP_NAME, __version__, cases, config, custody, device, pipeline, sources, tools
from ..jobs import MANAGER, Job, JobBusy

app = Flask(__name__)
app.secret_key = secrets.token_hex(32)
app.config.update(SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_HTTPONLY=True)

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")   # used with fullmatch()
FID_RE = re.compile(r"[0-9a-f]{40}")   # used with fullmatch()


# ------------------------------------------------------------------ security
def csrf_token() -> str:
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.before_request
def guard():
    if request.host.rsplit(":", 1)[0] not in ALLOWED_HOSTS:
        abort(403)
    if request.method == "POST":
        tok = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
        if not tok or not hmac.compare_digest(tok, session.get("csrf", "")):
            abort(400, "CSRF token missing or invalid - reload the page.")


QUIET = {"static", "api_job", "api_routes", "api_activity", "api_photos", "photo_thumb", "api_devices"}


@app.after_request
def audit_trail(resp):
    """Every case-level action in the GUI is appended to <case>/evidence/audit.jsonl."""
    cid = (request.view_args or {}).get("cid")
    if cid and request.endpoint not in QUIET and resp.status_code < 500:
        try:
            c = cases.Case(cid)
            if c.meta:
                # Requests a page of this app made itself carry Sec-Fetch-Site same-origin (or none when typed
                # into the address bar). Anything else (another site embedding a link) is recorded as unverified.
                site = request.headers.get("Sec-Fetch-Site", "")
                extra = {} if site in ("", "same-origin", "none") else {"origin": "UNVERIFIED cross-site " + site}
                custody.audit(c, f"{request.method} {request.endpoint}", request.full_path.rstrip("?")[:500],
                              status=resp.status_code, **extra)
        except (ValueError, OSError):      # bad id, or the case was deleted by this very request
            pass
    return resp


@app.after_request
def headers(resp):
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org https://basemaps.cartocdn.com; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; frame-ancestors 'self'; form-action 'self'")
    if request.endpoint == "static" and request.args.get("v"):
        resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def asset(name: str) -> str:
    """URL of a static file; the modification time in it lets the browser cache the file for good."""
    p = Path(app.static_folder) / name
    return url_for("static", filename=name, v=int(p.stat().st_mtime))


# global (not just context) so imported macros can use it too
app.jinja_env.globals.update(csrf_token=csrf_token)


@app.context_processor
def inject():
    return {"APP_NAME": APP_NAME, "VERSION": __version__, "asset": asset,
            "running_jobs": MANAGER.running()}


# ------------------------------------------------------------------ helpers
def get_case(cid: str) -> cases.Case:
    try:
        c = cases.Case(cid)
    except ValueError:
        abort(404)
    if not c.meta:
        abort(404)
    return c


def need_db(c: cases.Case):
    if not c.db_path.exists():
        abort(Response(render_template("not_analyzed.html", case=c), 409))
    con = c.db()
    g.setdefault("dbs", []).append(con)      # closed in close_dbs() at the end of the request
    return con


@app.errorhandler(JobBusy)
def job_busy(e):
    """A job was refused because the case already has one running: explain instead of failing."""
    flash(str(e), "err")
    cid = (request.view_args or {}).get("cid")
    running = next((j for j in MANAGER.running() if j.case_id == cid), None) if cid else None
    if running:
        return redirect(url_for("job_page", job_id=running.id))
    return redirect(url_for("case_manage", cid=cid) if cid else url_for("dashboard"))


@app.teardown_request
def close_dbs(exc=None):
    for con in g.pop("dbs", []):
        try:
            con.close()
        except Exception:
            pass


def busy_redirect(c: cases.Case, to: str):
    """Refuse destructive actions while a job runs for the case (or it is already being deleted)."""
    if MANAGER.busy(c.id):
        flash(f"A job is running for “{c.meta.get('name')}” - wait for it to finish or cancel it first.", "err")
        return redirect(to)
    return None


def kv(con, section: str) -> dict:
    return {r["key"]: r["value"] for r in con.execute("select key, value from kv where section=?", (section,))}


def esc_like(text: str) -> str:
    """Escape LIKE wildcards so a search for '50%' or 'a_b' matches literally (used with ESCAPE '\\')."""
    return str(text).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def paged(con, select: str, frm: str, where: list[str], params: list, order: str):
    page = min(max(1, request.args.get("page", 1, type=int)), 10_000_000)
    w = (" where " + " and ".join(where)) if where else ""
    total = con.execute(f"select count(*) {frm}{w}", params).fetchone()[0]
    rows = con.execute(f"select {select} {frm}{w} order by {order} limit ? offset ?",
                       params + [config.PAGE_SIZE, (page - 1) * config.PAGE_SIZE]).fetchall()
    pages = max(1, -(-total // config.PAGE_SIZE))
    return rows, {"page": page, "pages": pages, "total": total}


def chart(labels, values, unit="", kind="bar", link=None):
    return {"type": kind, "labels": list(labels), "values": [round(v or 0, 1) for v in values],
            "unit": unit, "link": link}


# ------------------------------------------------------------------ global pages
@app.route("/")
def dashboard():
    rows = []
    for c in cases.list_cases():
        sev = {}
        if c.db_path.exists():
            try:
                con = c.db()
                sev = {r[0]: r[1] for r in con.execute("select severity, count(*) from findings group by severity")}
                con.close()
            except Exception:
                pass
        rows.append({"case": c, "sev": sev, "running": any(j.case_id == c.id for j in MANAGER.running())})
    try:
        n_devices = len(device.list_udids())
    except Exception:
        n_devices = None
    return render_template("dashboard.html", rows=rows, missing=tools.missing_required(), data_dir=config.DATA_DIR,
                           n_analyzed=sum(1 for r in rows if r["case"].analyzed), n_devices=n_devices,
                           n_running=len(MANAGER.running()), n_deleted=sum(1 for e in custody.deletion_log()
                                                                           if e.get("status") == "deleted"),
                           n_alerts=sum(1 for r in rows if r["sev"].get("critical")))


@app.route("/devices")
def devices_page():
    return render_template("devices.html")


@app.route("/api/devices")
def api_devices():
    return jsonify(device.list_devices())


@app.route("/api/devices/<udid>/previous")
def api_previous(udid):
    """Is there an earlier backup of this phone a fast re-acquisition can start from?"""
    found = pipeline.previous_backup(udid)
    return jsonify({"case": found[0].meta.get("name"), "created": found[0].meta.get("created", "")[:16]} if found else {})


@app.post("/api/devices/<udid>/pair")
def api_pair(udid):
    if not re.fullmatch(r"[0-9A-Fa-f-]{20,50}", udid):
        abort(400)
    ok, msg = device.pair(udid)
    return jsonify({"ok": ok, "message": msg})


@app.route("/acquire", methods=["GET", "POST"])
def acquire():
    if request.method == "GET":
        return render_template("acquire.html", udid=request.args.get("udid", ""))
    udid = request.form.get("udid", "").strip()
    pw = request.form.get("password", "")
    if not udid or not pw:
        return render_template("acquire.html", udid=udid, error="Select a device and enter a backup password.")
    if request.form.get("password2") and request.form.get("password2") != pw:
        return render_template("acquire.html", udid=udid, error="Passwords do not match.")
    if device.backup_encrypted(udid) is False and request.form.get("password2") != pw:
        return render_template("acquire.html", udid=udid,
                               error="Backup encryption is off on this phone, so you are choosing a new password: enter it twice.")
    c = cases.create(request.form.get("name") or "iPhone", request.form.get("examiner", ""),
                     request.form.get("notes", ""), "device", udid=udid)
    opts = {"crashlogs": bool(request.form.get("crashlogs")), "update_iocs": bool(request.form.get("update_iocs")),
            "sysdiagnose": bool(request.form.get("sysdiagnose")), "keychain": bool(request.form.get("keychain")),
            "store_secrets": bool(request.form.get("store_secrets")), 
            "incremental": bool(request.form.get("incremental"))}
    job = MANAGER.start(Job(f"Acquire & analyze - {c.meta['name']}", c.id, pipeline.ACQUIRE_STEPS),
                        lambda j: pipeline.acquire(j, c, udid, pw, opts))
    return redirect(url_for("job_page", job_id=job.id))


@app.route("/import", methods=["GET", "POST"])
def import_page():
    if request.method == "GET":
        return render_template("import.html")
    path = Path(request.form.get("path", "").strip()).expanduser()
    path, kind = sources.find(path)
    if not kind:
        return render_template("import.html", form=request.form,
                               error=f"{path} is not an iPhone backup or file system image. Choose the folder that contains Manifest.db "
                                     "or Manifest.mbdb, or a .zip / .tar file system image.")
    c = cases.create(request.form.get("name") or path.name, request.form.get("examiner", ""),
                     request.form.get("notes", ""), "import", backup_path=str(path),
                     timezone=request.form.get("timezone") or None)
    pw = request.form.get("password", "")
    opts = {"update_iocs": bool(request.form.get("update_iocs")), "keychain": bool(request.form.get("keychain")),
            "store_secrets": bool(request.form.get("store_secrets")), 
            "incremental": bool(request.form.get("incremental"))}
    job = MANAGER.start(Job(f"Import & analyze - {c.meta['name']}", c.id, pipeline.IMPORT_STEPS),
                        lambda j: pipeline.import_backup(j, c, pw, opts))
    return redirect(url_for("job_page", job_id=job.id))


@app.route("/jobs/<job_id>")
def job_page(job_id):
    job = MANAGER.get(job_id) or abort(404)
    return render_template("job.html", job=job)


@app.route("/api/jobs/<job_id>")
def api_job(job_id):
    job = MANAGER.get(job_id) or abort(404)
    return jsonify(job.to_dict())


@app.post("/jobs/<job_id>/cancel")
def job_cancel(job_id):
    job = MANAGER.get(job_id) or abort(404)
    job.cancel()
    return redirect(url_for("job_page", job_id=job_id))


@app.route("/system")
def system():
    return render_template("system.html", tools=tools.check_all(), data_dir=config.DATA_DIR,
                           versions={t["name"]: tools.version(t["path"]) for t in tools.check_all()
                                     if t["ok"] and t["name"] in ("idevicebackup2", "mvt-ios")})


# ------------------------------------------------------------------ case pages
@app.route("/case/<cid>")
def case_overview(cid):
    c = get_case(cid)
    if not c.db_path.exists():
        return render_template("not_analyzed.html", case=c, jobs=MANAGER.for_case(cid))
    con = c.db()
    stats = {k: con.execute(f"select count(*) from {k}").fetchone()[0]
             for k in ("apps", "calls", "messages", "interactions", "sessions", "files", "events", "crashes",
                       "web_history")}
    findings = con.execute("""select * from findings order by case severity when 'critical' then 0
                              when 'warning' then 1 when 'good' then 2 else 3 end""").fetchall()
    days = con.execute("select * from daily order by day desc limit 30").fetchall()[::-1]
    top = con.execute("""select app, sum(files)+sum(interactions)*3+sum(opens)*5 score from app_daily
                         where day >= (select date(max(day), '-30 day') from app_daily)
                         and app not like 'iOS system%' group by app order by score desc limit 10""").fetchall()
    stats.update({k: con.execute(f"select count(*) from {k}").fetchone()[0]
                  for k in ("photos", "people", "notes", "wifi", "keychain", "sd_app_usage", "bluetooth", "recovered",
                            "routes")})
    def node(label, count, page, group, **kw):
        return {"label": label, "count": count, "href": url_for(page, cid=cid, **kw), "group": group}
    nodes = [node("Calls", stats["calls"], "case_comms", 0), node("Apps", stats["apps"], "case_apps", 2),
             node("Photos & videos", stats["photos"], "case_photos", 1), node("Messages", stats["messages"], "case_comms", 0, tab="messages"),
             node("Deleted records", stats["recovered"], "case_recovered", 3), node("GPS routes", stats["routes"], "case_map", 1),
             node("People", stats["people"], "case_people", 0), node("App opens", stats["sessions"], "case_usage", 2),
             node("Web visits", stats["web_history"], "case_web", 1), node("Keychain items", stats["keychain"], "case_keychain", 3),
             node("Wi-Fi networks", stats["wifi"], "case_connections", 2), node("Notes", stats["notes"], "case_notes", 0),
             node("Files", stats["files"], "case_files", 3), node("Crash logs", stats["crashes"], "case_logs", 2)]
    return render_template("case/overview.html", case=c, stats=stats, nodes=nodes, findings=findings,
                           ev=custody.evidence_summary(c), custody_n=len(custody.custody_log(c)),
                           setup=kv(con, "setup"), scan=kv(con, "scan"),
                           calls_chart=chart([d["day"][5:] for d in days], [d["calls"] for d in days], "calls"),
                           activity_chart=chart([d["day"][5:] for d in days],
                                                [d["files"] + d["comm_in"] + d["comm_out"] for d in days], "events"),
                           top_chart=chart([t["app"] for t in top], [t["score"] for t in top], "activity score",
                                           "hbar"),
                           jobs=MANAGER.for_case(cid))


@app.route("/case/<cid>/api/activity")
def api_activity(cid):
    """Events per day and hour for the last 60 days with data (file changes are left out: mostly system noise)."""
    con = need_db(get_case(cid))
    rows = con.execute("""select day, cast(substr(ts, 12, 2) as int) h, count(*) from events
                          where source != 'File changed' and length(ts) >= 13 and day <= date('now', '+1 day')
                          and day > (select date(max(day), '-60 day') from events
                                     where source != 'File changed' and day <= date('now', '+1 day'))
                          group by day, h""").fetchall()
    if not rows:
        return jsonify({"days": [], "grid": []})
    first, last = date.fromisoformat(min(r[0] for r in rows)), date.fromisoformat(max(r[0] for r in rows))
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    grid = {d: [0] * 24 for d in days}
    for d, h, n in rows:
        if 0 <= h < 24:
            grid[d][h] = n
    return jsonify({"days": days, "grid": [grid[d] for d in days]})


@app.route("/case/<cid>/device")
def case_device(cid):
    c = get_case(cid)
    con = need_db(c)
    return render_template("case/device.html", case=c, device=kv(con, "device"), live=kv(con, "device_live"),
                           backup=kv(con, "backup"), setup=kv(con, "setup"), counts=kv(con, "counts"))


@app.route("/case/<cid>/security")
def case_security(cid):
    c = get_case(cid)
    con = need_db(c)
    return render_template("case/security.html", case=c, scan=kv(con, "scan"), sd=kv(con, "sysdiag"),
                           shutdown=con.execute("""select path, count(*) n, max(flag) flag, min(day) a, max(day) b
                                                   from sd_shutdown group by path order by flag desc, n desc""").fetchall(),
                           odd_procs=con.execute("select * from sd_processes where flag > 0").fetchall(),
                           alerts=con.execute("select * from alerts").fetchall(),
                           findings=con.execute("select * from findings").fetchall(),
                           mvt_files=sorted(p.name for p in c.mvt_dir.glob("*.json")) if c.mvt_dir.exists() else [])


@app.route("/case/<cid>/mvt/<name>")
def case_mvt_file(cid, name):
    c = get_case(cid)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.(json|csv|log)", name):
        abort(404)
    p = c.mvt_dir / name
    if not p.exists():
        abort(404)
    return send_file(p.resolve(), mimetype="text/plain")


@app.route("/case/<cid>/apps")
def case_apps(cid):
    c = get_case(cid)
    con = need_db(c)
    sort = {"name": "name", "installed": "first_seen", "last": "last_seen desc", "size": "bytes desc"}.get(
        request.args.get("sort", "installed"), "first_seen")
    rows = con.execute(f"select * from apps order by {sort}").fetchall()
    first_use = kv(con, "setup").get("first_use_estimate", "")
    return render_template("case/apps.html", case=c, apps=rows, first_use=first_use,
                           sort=request.args.get("sort", "installed"),
                           domains=con.execute("select * from domains order by bytes desc limit 400").fetchall())


@app.route("/case/<cid>/app/<path:app_id>")
def case_app(cid, app_id):
    c = get_case(cid)
    con = need_db(c)
    a = con.execute("select * from apps where bundle=? or name=?", (app_id, app_id)).fetchone()
    name = a["name"] if a else app_id
    bundle = a["bundle"] if a else app_id
    daily = con.execute("select * from app_daily where app=? or app=? order by day", (name, bundle)).fetchall()
    sess = con.execute("""select count(*) n, sum(seconds)/60.0 m, min(day) a, max(day) b
                          from sessions where app=?""", (name,)).fetchone()
    hours = {r[0]: r[1] for r in con.execute("select hour, count(*) from sessions where app=? group by hour", (name,))}
    perms = con.execute("select * from permissions where app=? or app=?", (name, bundle)).fetchall()
    data = con.execute("select * from datausage where app=? or app=?", (name, bundle)).fetchone()
    dom = con.execute("""select domain, count(*) n, sum(size) b, min(ts) a, max(ts) z from files
                         where domain like ? escape '\\' or domain like ? escape '\\' group by domain""",
                      ("%" + esc_like(bundle), "%" + esc_like(bundle.split('.')[-1]) + "%")).fetchall()
    inter = con.execute("select direction, count(*) from interactions where app=? group by direction", (name,)).fetchall()
    last = daily[-60:]
    return render_template("case/app.html", case=c, a=a, name=name, bundle=bundle, sess=sess, perms=perms,
                           data=data, domains=dom, inter=inter, daily=daily,
                           act_chart=chart([d["day"][5:] for d in last],
                                           [d["files"] + d["interactions"] + d["opens"] for d in last], "events"),
                           min_chart=chart([d["day"][5:] for d in last], [d["session_min"] for d in last], "min")
                           if sess["n"] else None,
                           hour_chart=chart([f"{h:02d}" for h in range(24)], [hours.get(h, 0) for h in range(24)],
                                            "opens") if hours else None)


@app.route("/case/<cid>/daily")
def case_daily(cid):
    c = get_case(cid)
    con = need_db(c)
    since = request.args.get("since", "")
    where, params = [], []
    if DAY_RE.fullmatch(since):
        where.append("day >= ?")
        params.append(since)
    else:
        fu = kv(con, "setup").get("first_use_estimate", "")
        if fu and not request.args.get("all"):
            where.append("day >= ?")
            params.append(fu)
    w = (" where " + " and ".join(where)) if where else ""
    rows = con.execute(f"select * from daily{w} order by day desc", params).fetchall()
    apps_by_day = {}
    for r in con.execute(f"""select day, app, files + interactions*3 + opens*5 s from app_daily{w}
                             and app not like 'iOS system%' order by day, s desc""" if w else
                         """select day, app, files + interactions*3 + opens*5 s from app_daily
                            where app not like 'iOS system%' order by day, s desc""", params):
        apps_by_day.setdefault(r[0], [])
        if len(apps_by_day[r[0]]) < 6:
            apps_by_day[r[0]].append(r[1])
    asc = rows[::-1][-90:]
    return render_template("case/daily.html", case=c, rows=rows, apps_by_day=apps_by_day,
                           show_all=bool(request.args.get("all")),
                           chart_calls=chart([d["day"][5:] for d in asc], [d["talk_min"] for d in asc], "talk min"),
                           chart_sessions=chart([d["day"][5:] for d in asc], [d["session_min"] for d in asc],
                                                "min in measured apps"))


@app.route("/case/<cid>/day/<day>")
def case_day(cid, day):
    c = get_case(cid)
    if not DAY_RE.fullmatch(day):
        abort(404)
    con = need_db(c)
    d = con.execute("select * from daily where day=?", (day,)).fetchone()
    apps = con.execute("""select * from app_daily where day=? order by opens*5 + interactions*3 + files desc""",
                       (day,)).fetchall()
    hours = {r[0]: r[1] for r in con.execute(
        "select cast(substr(ts,12,2) as int), count(*) from events where day=? and source != 'File changed' "
        "group by 1", (day,))}
    src = request.args.get("source", "")
    where, params = ["day = ?"], [day]
    if src:
        where.append("source = ?")
        params.append(src)
    events, pg = paged(con, "*", " from events", where, params, "ts")
    sources = [r[0] for r in con.execute("select distinct source from events where day=?", (day,))]
    prev = con.execute("select max(day) from daily where day < ?", (day,)).fetchone()[0]
    nxt = con.execute("select min(day) from daily where day > ?", (day,)).fetchone()[0]
    day_routes = con.execute("select * from routes where day=?", (day,)).fetchall()
    return render_template("case/day.html", case=c, day=day, d=d, apps=apps, events=events, pg=pg, day_routes=day_routes,
                           sources=sources, source=src, prev=prev, nxt=nxt,
                           hour_chart=chart([f"{h:02d}" for h in range(24)], [hours.get(h, 0) for h in range(24)],
                                            "events"))


@app.route("/case/<cid>/timeline")
def case_timeline(cid):
    c = get_case(cid)
    con = need_db(c)
    f = {k: request.args.get(k, "").strip() for k in ("source", "app", "q", "from", "to")}
    where, params = [], []
    if f["source"]:
        where.append("source = ?")
        params.append(f["source"])
    if f["app"]:
        where.append("app like ? escape '\\'")
        params.append("%" + esc_like(f['app']) + "%")
    if f["q"]:
        where.append("(detail like ? escape '\\' or event like ? escape '\\' or app like ? escape '\\')")
        params += ["%" + esc_like(f['q']) + "%"] * 3
    if DAY_RE.fullmatch(f["from"]):
        where.append("day >= ?")
        params.append(f["from"])
    if DAY_RE.fullmatch(f["to"]):
        where.append("day <= ?")
        params.append(f["to"])
    if request.args.get("hide_files") and not f["source"]:
        where.append("source != 'File changed'")
    order = "ts desc" if request.args.get("order", "desc") == "desc" else "ts"
    rows, pg = paged(con, "*", " from events", where, params, order)
    sources = con.execute("select source, count(*) n from events group by source order by n desc").fetchall()
    return render_template("case/timeline.html", case=c, rows=rows, pg=pg, f=f, sources=sources,
                           hide_files=bool(request.args.get("hide_files")), order=order)


@app.route("/case/<cid>/usage")
def case_usage(cid):
    c = get_case(cid)
    con = need_db(c)
    sess = con.execute("""select app, count(*) opens, sum(seconds)/3600.0 hours, count(distinct day) days,
                          min(day) first, max(day) last from sessions group by app order by hours desc""").fetchall()
    per_day = con.execute("select day, app, sum(seconds)/60.0 m from sessions group by day, app order by day").fetchall()
    days = sorted({r["day"] for r in per_day})[-45:]
    series = {}
    for r in per_day:
        series.setdefault(r["app"], {})[r["day"]] = r["m"]
    charts = [(app, chart([d[5:] for d in days], [vals.get(d, 0) for d in days], "min")) for app, vals in series.items()]
    data = con.execute("select * from datausage order by wwan_mb + wifi_mb desc").fetchall()
    top_apps = con.execute("""select app, count(distinct day) days, sum(files) files, sum(interactions) inter,
                              round(sum(net_mb)) net from app_daily where app not like 'iOS system%'
                              group by app order by days desc limit 60""").fetchall()
    return render_template("case/usage.html", case=c, sess=sess, charts=charts, data=data[:60], top_apps=top_apps,
                           data_chart=chart([d["app"] for d in data[:15]], [d["wwan_mb"] for d in data[:15]],
                                            "MB mobile", "hbar"))


@app.route("/case/<cid>/screentime")
def case_screentime(cid):
    c = get_case(cid)
    con = need_db(c)
    sd = kv(con, "sysdiag")
    days = con.execute("""select day, sum(screen_s)/60.0 m, sum(background_s)/60.0 b from sd_app_usage
                          group by day order by day""").fetchall()
    sel = request.args.get("day") or ""
    w, params = ("where day = ?", [sel]) if sel else ("", [])
    apps = con.execute(f"""select app, bundle, sum(screen_s)/60.0 m, sum(background_s)/60.0 b, count(distinct day) d
                           from sd_app_usage {w} group by bundle order by m desc""", params).fetchall()
    hours = {r[0]: r[1] for r in con.execute(f"select hour, sum(screen_s)/60.0 from sd_app_usage {w} group by hour", params)}
    screen = con.execute(f"select state, count(*) from sd_screen {w} group by state", params).fetchall()
    return render_template(
        "case/screentime.html", case=c, sd=sd, days=days, apps=apps, sel=sel, screen=dict(screen),
        day_chart=chart([d["day"][5:] for d in days], [d["m"] for d in days], "min"),
        hour_chart=chart([f"{h:02d}" for h in range(24)], [hours.get(h, 0) for h in range(24)], "min"),
        app_chart=chart([a["app"] for a in apps[:15]], [a["m"] for a in apps[:15]], "min", "hbar"),
        notif=con.execute("select * from sd_notifications order by count desc limit 60").fetchall(),
        installs=con.execute("select * from sd_installs order by ts desc").fetchall(),
        fg=con.execute(f"select * from sd_foreground {w} order by start desc limit 300", params).fetchall(),
        battery=con.execute("select ts, level from sd_battery order by ts").fetchall())


@app.route("/case/<cid>/comms")
def case_comms(cid):
    c = get_case(cid)
    con = need_db(c)
    tab = request.args.get("tab", "calls")
    ctx = {"case": c, "tab": tab}
    if tab == "calls":
        q = request.args.get("q", "").strip()
        where, params = [], []
        if q:
            where.append("number like ? escape '\\'")
            params.append("%" + esc_like(q) + "%")
        ctx["rows"], ctx["pg"] = paged(con, "*", " from calls", where, params, "ts desc")
        ctx["q"] = q
        ctx["summary"] = con.execute("""select count(*) n, sum(duration)/3600.0 h, sum(duration=0) missed,
                                        min(day) a, max(day) b from calls""").fetchone()
        ctx["top"] = con.execute("""select number, count(*) n, sum(duration)/60.0 m from calls
                                    group by number order by n desc limit 15""").fetchall()
        m = con.execute("select substr(day,1,7) mo, count(*) n from calls group by mo order by mo").fetchall()
        ctx["month_chart"] = chart([r["mo"] for r in m], [r["n"] for r in m], "calls")
    elif tab == "messages":
        ctx["chats"] = con.execute("""select chat, count(*) n, sum(from_me) sent, max(ts) last, group_concat(distinct service) svc
                                      from messages group by chat order by last desc""").fetchall()
        chat = request.args.get("chat")
        if chat is not None:
            ctx["chat"] = chat
            ctx["msgs"] = con.execute("select * from messages where chat=? order by ts", (chat,)).fetchall()
    elif tab == "apps":
        ctx["by_app"] = con.execute("""select app, count(*) n, sum(direction='outgoing') out,
                                       sum(direction='incoming') inc, min(day) a, max(day) b from interactions
                                       group by app order by n desc""").fetchall()
        ctx["stores"] = con.execute("select * from message_stores").fetchall()
    return render_template("case/comms.html", **ctx)


@app.route("/case/<cid>/health")
def case_health(cid):
    c = get_case(cid)
    con = need_db(c)
    tot = con.execute("""select count(*) days, sum(steps) steps, sum(km) km, sum(cycling_km) cyc, sum(flights) fl,
                         sum(kcal) kcal, min(day) a, max(day) b, max(steps) best from health_daily""").fetchone()
    best = con.execute("select * from health_daily order by steps desc limit 1").fetchone()
    months = con.execute("""select substr(day,1,7) mo, sum(steps) s, sum(km) km from health_daily
                            group by mo order by mo""").fetchall()
    last = con.execute("select * from health_daily order by day desc limit 60").fetchall()[::-1]
    return render_template("case/health.html", case=c, tot=tot, best=best, months=months[::-1],
                           workouts=con.execute("select * from workouts order by start desc").fetchall(),
                           types=con.execute("select * from health_types order by samples desc").fetchall(),
                           sources=con.execute("select * from health_sources").fetchall(),
                           month_chart=chart([m["mo"] for m in months[-24:]], [m["km"] for m in months[-24:]], "km"),
                           day_chart=chart([d["day"][5:] for d in last], [d["steps"] for d in last], "steps"))


ACTIVITY_COLORS = {"Walking": "var(--series-1)", "Running": "var(--series-2)", "Cycling": "var(--series-3)"}


def route_color(activity: str) -> str:
    return ACTIVITY_COLORS.get(activity, "var(--series-4)")


@app.route("/case/<cid>/map")
def case_map(cid):
    c = get_case(cid)
    con = need_db(c)
    routes = con.execute("select * from routes order by start desc").fetchall()
    workouts = con.execute("select * from workouts order by start desc").fetchall()
    focus = request.args.get("route", type=int)
    legend = sorted({r["activity"] for r in routes})
    return render_template("case/map.html", case=c, routes=routes, workouts=workouts, focus=focus,
                           legend=[(a, route_color(a)) for a in legend], color=route_color,
                           totals=con.execute("select count(*) n, sum(points) p, sum(km) km, min(day) a, max(day) b "
                                              "from routes").fetchone())


@app.route("/case/<cid>/api/routes")
def api_routes(cid):
    c = get_case(cid)
    con = need_db(c)
    out = []
    for r in con.execute("select * from routes order by start"):
        pts = con.execute("select lat, lon, ts, speed, alt from route_points where route_id=? order by ts",
                          (r["id"],)).fetchall()
        step = max(1, len(pts) // 4000)  # keep the browser fast on very long routes
        out.append({"id": r["id"], "label": f"{r['activity']} · {r['start']}", "color": route_color(r["activity"]),
                    "points": [[p[0], p[1], p[2], p[3], p[4]] for p in pts[::step]]})
    return jsonify({"routes": out})


@app.route("/case/<cid>/routes.gpx")
def case_routes_gpx(cid):
    """GPX 1.1 export - opens in Google Earth, QGIS, Strava, gpx.studio..."""
    from xml.sax.saxutils import escape
    c = get_case(cid)
    con = need_db(c)
    rid = request.args.get("route", type=int)
    rows = con.execute("select * from routes" + (" where id=?" if rid is not None else "") + " order by start",
                       (rid,) if rid is not None else ()).fetchall()
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="iOS Forensic Lab" xmlns="http://www.topografix.com/GPX/1/1">']
    for r in rows:
        parts.append(f"<trk><name>{escape(r['activity'] + ' ' + r['start'])}</name><trkseg>")
        for lat, lon, alt, ts in con.execute("select lat, lon, alt, ts from route_points where route_id=? order by ts",
                                             (r["id"],)):
            parts.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}"><ele>{(alt or 0):.1f}</ele>'
                         f"<time>{escape(ts.replace(' ', 'T'))}</time></trkpt>")
        parts.append("</trkseg></trk>")
    parts.append("</gpx>")
    name = f"{cid}-route-{rid}.gpx" if rid is not None else f"{cid}-routes.gpx"
    return Response("\n".join(parts), mimetype="application/gpx+xml",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@app.route("/case/<cid>/permissions")
def case_permissions(cid):
    c = get_case(cid)
    con = need_db(c)
    rows = con.execute("select app, service, allowed, ts from permissions order by app").fetchall()
    services = sorted({r["service"] for r in rows})
    matrix = {}
    for r in rows:
        matrix.setdefault(r["app"], {})[r["service"]] = r["allowed"]
    return render_template("case/permissions.html", case=c, services=services, matrix=matrix,
                           loc=con.execute("select * from location_clients order by system, app").fetchall())


@app.route("/case/<cid>/web")
def case_web(cid):
    c = get_case(cid)
    con = need_db(c)
    q = request.args.get("q", "").strip()
    where, params = ([], []) if not q else (["url like ? escape '\\'"], ["%" + esc_like(q) + "%"])
    rows, pg = paged(con, "*", " from web_history", where, params, "ts desc")
    doms = con.execute("""select substr(url, instr(url,'//')+2, instr(substr(url, instr(url,'//')+2),'/')-1) d,
                          count(*) n from web_history group by d order by n desc limit 20""").fetchall()
    return render_template("case/web.html", case=c, rows=rows, pg=pg, q=q, doms=doms)


@app.route("/case/<cid>/files")
def case_files(cid):
    c = get_case(cid)
    con = need_db(c)
    f = {k: request.args.get(k, "").strip() for k in ("app", "category", "q")}
    where, params = [], []
    if f["app"]:
        where.append("app = ?")
        params.append(f["app"])
    if f["category"]:
        where.append("category = ?")
        params.append(f["category"])
    if f["q"]:
        where.append("path like ? escape '\\'")
        params.append("%" + esc_like(f['q']) + "%")
    rows, pg = paged(con, "*", " from files", where, params, "ts desc")
    cats = con.execute("select category, count(*) n, sum(size) b from files group by category order by n desc").fetchall()
    apps = [r[0] for r in con.execute("select app from domains order by app")]
    return render_template("case/files.html", case=c, rows=rows, pg=pg, f=f, cats=cats, apps=apps,
                           has_files=bool(c.decrypted_dir and c.decrypted_dir.exists()))


@app.route("/case/<cid>/file/<file_id>")
def case_file(cid, file_id):
    c = get_case(cid)
    if not FID_RE.fullmatch(file_id) or not c.decrypted_dir:
        abort(404)
    con = need_db(c)
    r = con.execute("select path from files where file_id=?", (file_id,)).fetchone() or abort(404)
    p = c.decrypted_dir / file_id[:2] / file_id
    if not p.exists():
        abort(404)
    return send_file(p.resolve(), as_attachment=True, download_name=Path(r["path"]).name or file_id)


@app.route("/case/<cid>/logs")
def case_logs(cid):
    c = get_case(cid)
    con = need_db(c)
    kinds = con.execute("select process, kind, count(*) n, min(day) a, max(day) b from crashes "
                        "group by process, kind order by n desc").fetchall()
    rows = con.execute("select * from crashes order by ts desc").fetchall()
    return render_template("case/logs.html", case=c, kinds=kinds, rows=rows)


@app.route("/case/<cid>/logs/view")
def case_log_view(cid):
    c = get_case(cid)
    rel = request.args.get("f", "")
    p = (c.path / rel).resolve()
    base = c.logs_dir.resolve()
    if not rel or base not in p.parents or not p.is_file():
        abort(404)
    text = p.read_text(errors="replace")[:400_000]
    return render_template("case/log_view.html", case=c, name=p.name, text=text)


@app.route("/case/<cid>/report")
def case_report_page(cid):
    c = get_case(cid)
    tables = ["apps", "daily", "app_daily", "events", "calls", "messages", "interactions", "sessions", "datausage",
              "permissions", "location_clients", "web_history", "health_daily", "workouts", "routes", "route_points", "crashes", "files", "findings",
              "message_stores", "sd_app_usage", "sd_foreground", "sd_screen", "sd_battery", "sd_notifications",
              "sd_installs", "sd_shutdown", "sd_processes", "photos", "contacts", "contact_points", "people", "wifi",
              "bluetooth", "accounts", "notes", "calendar", "voicemail", "keychain", "recovered_dbs", "recovered"]
    return render_template("case/report.html", case=c, tables=tables,
                           has_report=(c.path / "report.html").exists(), exports=artifacts.exports(c))


@app.route("/case/<cid>/report.html")
def case_report_file(cid):
    c = get_case(cid)
    p = c.path / "report.html"
    if not p.exists():
        abort(404)
    return send_file(p.resolve(), as_attachment=bool(request.args.get("download")),
                     download_name=f"{cid}-report.html")


@app.route("/case/<cid>/export/<table>.csv")
def case_export(cid, table):
    c = get_case(cid)
    con = need_db(c)
    valid = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    if table not in valid:
        abort(404)
    cur = con.execute(f"select * from {table}")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([d[0] for d in cur.description])
    w.writerows(cur)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={cid}-{table}.csv"})


@app.route("/case/<cid>/manage")
def case_manage(cid):
    c = get_case(cid)
    sd = sorted(p.name for p in (c.path / "sysdiagnose").glob("*.tar.gz")) if (c.path / "sysdiagnose").exists() else []
    store = cases.storage(c)
    return render_template("case/manage.html", case=c, jobs=MANAGER.for_case(cid), sysdiags=sd, store=store,
                           original=cases.ORIGINAL,
                           store_total=sum(x["bytes"] for x in store),
                           connected=(c.meta.get("udid") in device.list_udids()) if c.meta.get("udid") else False,
                           running=MANAGER.busy(cid),
                           colors=["#2563eb", "#ea6a1f", "#0d9488", "#d99a06", "#7c3aed", "#db2777", "#0891b2", "#65a30d", "#64748b"])


@app.post("/case/<cid>/details")
def case_edit(cid):
    c = get_case(cid)
    old = {k: c.meta.get(k, "") for k in ("name", "examiner", "notes")}
    new = {k: request.form.get(k, "").strip()[:2000] for k in old}
    if not new["name"]:
        abort(400, "The case needs a name.")
    if new != old:
        c.meta.update(new)
        c.save()
        custody.custody(c, "details edited", "; ".join(f"{k}: '{old[k]}' -> '{new[k]}'" for k in old if old[k] != new[k]))
        flash("Case details saved.", "ok")
    return redirect(url_for("case_manage", cid=cid))


@app.post("/case/<cid>/reanalyze")
def case_reanalyze(cid):
    c = get_case(cid)
    if not c.decrypted_dir:
        abort(409)
    job = MANAGER.start(Job(f"Re-analyze - {c.meta.get('name')}", c.id, pipeline.ANALYZE_STEPS),
                        lambda j: pipeline.reanalyze(j, c))
    return redirect(url_for("job_page", job_id=job.id))


@app.post("/case/<cid>/sysdiagnose/collect")
def case_sysdiag_collect(cid):
    c = get_case(cid)
    udid = request.form.get("udid") or c.meta.get("udid") or ""
    if udid not in device.list_udids():
        abort(409, "The phone for this case is not connected.")
    job = MANAGER.start(Job(f"Sysdiagnose - {c.meta.get('name')}", c.id, pipeline.SYSDIAG_STEPS),
                        lambda j: pipeline.collect_sysdiagnose(j, c, udid))
    return redirect(url_for("job_page", job_id=job.id))


@app.post("/case/<cid>/sysdiagnose/import")
def case_sysdiag_import(cid):
    c = get_case(cid)
    src = Path(request.form.get("path", "").strip()).expanduser()
    if not src.is_file() or not src.name.endswith(".tar.gz"):
        abort(400, "Give the path of a sysdiagnose_….tar.gz file.")
    job = MANAGER.start(Job(f"Import sysdiagnose - {c.meta.get('name')}", c.id, pipeline.SYSDIAG_IMPORT_STEPS),
                        lambda j: pipeline.import_sysdiagnose(j, c, src))
    return redirect(url_for("job_page", job_id=job.id))


@app.post("/case/<cid>/delete-decrypted")
def case_delete_decrypted(cid):
    get_case(cid)
    if request.form.get("confirm") != "DELETE":
        abort(400, "Type DELETE to confirm.")
    return case_delete_component(cid, "decrypted")


@app.post("/case/<cid>/delete")
def case_delete(cid):
    c = get_case(cid)
    if request.form.get("confirm") != c.id:
        abort(400, "Type the case ID to confirm.")
    back = url_for("case_manage", cid=cid) if request.form.get("from") == "manage" else url_for("dashboard")
    refused = busy_redirect(c, back)
    if refused:
        return refused
    try:
        size = cases.delete_case(c)
    except ValueError as e:
        flash(str(e), "err")
        return redirect(back)
    flash(f"Case “{c.meta.get('name')}” deleted ({size / 1e9:.2f} GB freed) and recorded in the deletion log. "
          "Backups imported from other folders were not touched.", "ok")
    return redirect(url_for("dashboard"))


@app.post("/case/<cid>/storage/<key>/delete")
def case_delete_component(cid, key):
    c = get_case(cid)
    comp = next((x for x in cases.COMPONENTS if x[0] == key), None) or abort(404)
    word = c.id if key in cases.ORIGINAL else "DELETE"
    if request.form.get("confirm") != word:
        abort(400, "Type the case ID to confirm." if key in cases.ORIGINAL else "Type DELETE to confirm.")
    refused = busy_redirect(c, url_for("case_manage", cid=cid))
    if refused:
        return refused
    try:
        freed = cases.delete_component(c, key)
    except ValueError as e:
        flash(str(e), "err")
        return redirect(url_for("case_manage", cid=cid))
    msg = f"{comp[1]} deleted ({freed / 1e9:.2f} GB freed)."
    if key == "decrypted" and c.meta.get("decrypted_path"):
        msg += (f" Note: this case uses a decrypted copy outside the case folder ({c.meta['decrypted_path']}). "
                "It was not deleted - remove it yourself if it's no longer needed.")
    flash(msg, "ok")
    return redirect(url_for("case_manage", cid=cid))


@app.route("/deletions")
def deletions():
    ok, bad = custody.verify_chain(custody.deletions_path())
    return render_template("deletions.html", rows=list(reversed(custody.deletion_log())), chain_ok=ok, bad=bad)


# ------------------------------------------------------------------ template filters
@app.template_filter("mb")
def f_mb(b):
    b = b or 0
    if b >= 1e9:
        return f"{b / 1e9:,.2f} GB"
    if b >= 1e6:
        return f"{b / 1e6:,.1f} MB"
    return f"{b / 1e3:,.0f} KB" if b >= 1e3 else f"{b} B"


@app.template_filter("num")
def f_num(v, nd=0):
    try:
        return f"{float(v or 0):,.{nd}f}"
    except (TypeError, ValueError):
        return v


@app.template_filter("dur")
def f_dur(sec):
    sec = float(sec or 0)
    if sec < 60:
        return f"{sec:.0f}s"
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s:02d}s"


@app.template_filter("loads")
def f_loads(s):
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return {}


from . import artifacts, forensics  # noqa: E402  (register their pages)
_PAGES = artifacts, forensics
