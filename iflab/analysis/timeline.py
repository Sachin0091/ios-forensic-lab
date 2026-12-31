"""Master event timeline + day-by-day summary + per-app per-day activity."""
import csv

from .common import Ctx, open_ro


def events(ctx: Ctx) -> int:
    con = ctx.con
    ins = "insert into events values (?,?,?,?,?,?)"
    con.execute("""insert into events select ts, day, 'Phone call', 'Phone',
                    case when duration > 0 then 'call' else 'missed / not connected' end,
                    coalesce(number,'') || '  (' || cast(round(duration) as int) || ' s)' from calls where ts != ''""")
    con.execute("""insert into events select ts, day, 'Message', coalesce(service,'SMS'),
                   case when from_me then 'sent' else 'received' end, chat from messages where ts != ''""")
    con.execute("""insert into events select ts, day, 'App interaction', app, direction, target
                   from interactions where ts != ''""")
    con.execute("""insert into events select start, day, 'App session', app, 'app opened',
                   cast(round(seconds/60.0, 1) as text) || ' min' from sessions""")
    con.execute("""insert into events select ts, day, 'Web', source, 'visit', url from web_history where ts != ''""")
    con.execute("""insert into events select ts, day, 'Crash / diagnostic', process, kind, file from crashes""")
    con.execute("""insert into events select start, day, 'Workout', activity,
                   case when route_id is not null then 'workout with GPS route' else 'workout' end,
                   cast(minutes as text) || ' min, ' || cast(km as text) || ' km' from workouts where start != ''""")
    con.execute("""insert into events select ts, day, 'File changed', app, category, path
                   from files where ts != ''""")
    con.execute("""insert into events select purchased || ' 00:00:00', purchased, 'App Store', name,
                   'first downloaded on Apple ID', version from apps where purchased != ''""")
    con.execute("""insert into events select first_seen, substr(first_seen,1,10), 'App install', name,
                   'first data on this phone', arrival from apps where first_seen != ''""")
    # sysdiagnose: app installs / uninstalls, reboots, screen-time sessions
    con.execute("""insert into events select ts, day, 'App install log', app, action, bundle || ' ' || detail
                   from sd_installs where ts != ''""")
    con.execute("""insert into events select ts, day, 'Reboot (shutdown.log)', '', 'process delayed shutdown', path
                   from sd_shutdown where ts != '' and flag > 0""")
    con.execute("""insert into events select start, day, 'Screen time', app, 'in foreground',
                   cast(round(seconds/60.0, 1) as text) || ' min' from sd_foreground where seconds >= 5""")
    con.execute("""insert into events select ts, day, 'Photo', source, media || case when trashed then ' (recently deleted)' else '' end,
                   coalesce(nullif(original_name,''), filename) || case when lat is not null then ' · GPS' else '' end
                   from photos where ts != ''""")
    con.execute("""insert into events select ts, day, 'Note', folder, case when deleted then 'note (deleted)' else 'note created' end,
                   title from notes where ts != ''""")
    con.execute("""insert into events select ts, day, 'Calendar', calendar, 'event', title from calendar where ts != ''""")
    con.execute("""insert into events select added, substr(added,1,10), 'Wi-Fi', ssid, 'network added', status
                   from wifi where added != ''""")
    con.execute("""insert into events select joined_user, substr(joined_user,1,10), 'Wi-Fi', ssid, 'joined by user', ''
                   from wifi where joined_user != ''""")
    con.execute("""insert into events select last_connected, substr(last_connected,1,10), 'Bluetooth', name,
                   'last connected', kind from bluetooth where last_connected != ''""")
    con.execute("""insert into events select created, substr(created,1,10), 'Account', type, 'account added', owner
                   from accounts where created != ''""")
    con.execute("""insert into events select created, substr(created,1,10), 'Contact', name, 'contact created', org
                   from contacts where created != ''""")
    # Dated rows of the artifact engine that no table above already covers
    art = ctx.case.path / "artifacts.db"
    if art.exists():
        import json
        a = open_ro(art)
        for key, label, cols in a.execute("select key, timeline, columns from catalog where timeline != '' and rows > 0").fetchall():
            kinds = [k for _, k in json.loads(cols)]
            t = next(i for i, k in enumerate(kinds) if k.startswith("t:"))
            rest = [i for i, k in enumerate(kinds) if not k.startswith("t:")][:4]
            q = f"select c{t}, {', '.join(f'c{i}' for i in rest)} from a_{key} where c{t} != ''"
            con.executemany(ins, ((r[0], r[0][:10], label, "", str(r[1] or "")[:120], " · ".join(str(x)[:160] for x in r[2:] if x not in (None, "")))
                                  for r in a.execute(q)))
        a.close()
    # Everything else mvt put in its timeline (permissions, shortcuts, calendar, analytics, ...)
    p = ctx.mvt / "timeline.csv"
    skip = {"Calls", "SMS", "InteractionC", "SafariHistory", "Manifest", "SafariBrowserState", "Calendar", "TCC", "Applications",
            "LocationdClients", "OSAnalyticsADDaily", "WebkitResourceLoadStatistics"}
    if p.exists():
        rows = []
        with open(p, newline="", errors="replace") as f:
            for r in csv.DictReader(f):
                if r.get("Plugin") in skip:
                    continue
                ts, day = ctx.local(r.get("UTC Timestamp"))
                if ts:
                    rows.append((ts, day, "mvt: " + (r.get("Plugin") or ""), "", r.get("Event", ""),
                                 (r.get("Description") or r.get("Data") or "")[:400]))
        con.executemany(ins, rows)
    return con.execute("select count(*) from events").fetchone()[0]


def daily(ctx: Ctx):
    con = ctx.con
    # per-app per-day: files written, interactions
    con.execute("""insert into app_daily(day, app, files) select day, app, count(*) from files
                   where day != '' and app not like 'iOS system%' group by day, app
                   on conflict(day, app) do update set files = excluded.files""")
    con.execute("""insert into app_daily(day, app, interactions) select day, app, count(*) from interactions
                   group by day, app on conflict(day, app) do update set interactions = excluded.interactions""")
    # map bundle ids / group containers in app_daily to friendly app names (merging duplicates)
    rows = con.execute("select day, app, files, interactions, net_mb, opens, session_min, screen_min from app_daily").fetchall()
    con.execute("delete from app_daily")
    merged = {}
    for day, app, *vals in rows:
        key = (day, ctx.name(app) if not app.startswith("iOS system") else app)
        cur = merged.setdefault(key, [0, 0, 0.0, 0, 0.0, 0.0])
        for i, v in enumerate(vals):
            cur[i] += v or 0
    con.executemany("insert into app_daily values (?,?,?,?,?,?,?,?)",
                    [(d, a, *v) for (d, a), v in merged.items()])

    days = {r[0] for r in con.execute("select distinct day from events where day != ''")}
    first_use = con.execute("select value from kv where section='setup' and key='first_use_estimate'").fetchone()
    lo = first_use[0] if first_use else ""

    def by_day(sql):
        return {r[0]: r[1:] for r in con.execute(sql)}

    calls = by_day("select day, count(*), sum(duration)/60.0 from calls group by day")
    sms = by_day("select day, count(*) from messages group by day")
    ic = by_day("select day, sum(direction='incoming'), sum(direction='outgoing') from interactions group by day")
    ses = by_day("select day, count(*), sum(seconds)/60.0 from sessions group by day")
    hd = by_day("select day, steps, km from health_daily")
    cr = by_day("select day, count(*) from crashes group by day")
    fl = by_day("select day, count(*) from files where app not like 'iOS system%' group by day")
    act = by_day("select day, count(distinct app) from app_daily group by day")
    web = by_day("select day, count(*) from web_history group by day")
    scr = by_day("select day, sum(screen_s)/60.0 from sd_app_usage group by day")
    rows = []
    for d in sorted(days):
        if lo and d < lo and d not in hd:
            continue
        rows.append((d, *(calls.get(d) or (0, 0)), *(sms.get(d) or (0,)), *(ic.get(d) or (0, 0)),
                     *(ses.get(d) or (0, 0)), *(hd.get(d) or (0, 0)), *(cr.get(d) or (0,)),
                     *(fl.get(d) or (0,)), *(act.get(d) or (0,)), *(web.get(d) or (0,)), *(scr.get(d) or (0,))))
    con.executemany("insert or replace into daily values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def run(ctx: Ctx) -> int:
    n = events(ctx)
    daily(ctx)
    ctx.log(f"   timeline: {n:,} events")
    return n
