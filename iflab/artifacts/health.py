"""Apple Health: every sample type as its own table, sleep, workouts, routes, sources and connected devices."""
from ..analysis.health import ACTIVITIES, TYPES, UNITS
from .engine import artifact, sql

SEC, META = "HealthDomain/Health/healthdb_secure.sqlite", "HealthDomain/Health/healthdb.sqlite"
CAT = "Health & fitness"


def _sources(src) -> dict:
    """provenance id -> (source name, product type, OS version, time zone)"""
    names = {}
    for f in src.files(META):
        names = {r[0]: r[1] for r in src.query(f, "select ROWID, name from sources")}
    out = {}
    for f in src.files(SEC):
        for pid, sid, product, build, major, minor, patch, tz in src.query(f, """select ROWID, source_id, origin_product_type,
                origin_build, origin_major_version, origin_minor_version, origin_patch_version, tz_name from data_provenances"""):
            ver = ".".join(str(x) for x in (major, minor, patch) if x is not None).removesuffix(".0") if major else build or ""
            out[pid] = (names.get(sid, ""), product or "", ver, tz or "")
    return out


def _samples(code, factor, unit):
    def run(src):
        prov = _sources(src)
        blank = ("", "", "", "")
        for f in src.files(SEC):
            src.use(f)
            for start, end, v, p in src.query(f, f"""select s.start_date, s.end_date, q.quantity, o.provenance from samples s
                    left join quantity_samples q on q.data_id = s.data_id left join objects o on o.data_id = s.data_id
                    where s.data_type = {code} order by s.start_date"""):
                n = prov.get(p, blank)
                yield start, end, None if v is None else round(v * factor, 4), round((end or 0) - (start or 0), 1), n[0], n[1], n[3]
    return run


# one table per quantity type, in everyday units
for _code, (_factor, _unit) in UNITS.items():
    artifact(f"health_{_code}", CAT, TYPES[_code], f"Every {TYPES[_code].lower()} sample stored by Health, in {_unit}.",
             [("Start", "t:apple"), ("End", "t:apple"), f"Value ({_unit})", "Duration (s)", "Source", "Recorded by", "Time zone"],
             search=False)(_samples(_code, _factor, _unit))

SLEEP = {0: "In bed", 1: "Asleep", 2: "Awake", 3: "Core sleep", 4: "Deep sleep", 5: "REM sleep"}


@artifact("health_sleep", CAT, "Sleep stages", "Every sleep stage recorded by the watch or phone.",
          [("Start", "t:apple"), ("End", "t:apple"), "Stage", "Minutes", "Source", "Recorded by"])
def sleep(src):
    prov = _sources(src)
    for f in src.files(SEC):
        src.use(f)
        for a, b, v, p in src.query(f, """select s.start_date, s.end_date, c.value, o.provenance from samples s
                join category_samples c on c.data_id = s.data_id left join objects o on o.data_id = s.data_id
                where s.data_type = 63 order by s.start_date"""):
            n = prov.get(p, ("", "", "", ""))
            yield a, b, SLEEP.get(v, f"Value {v}"), round((b - a) / 60, 1), n[0], n[1]


@artifact("health_nights", CAT, "Sleep by night", "Sleep stages combined into nights. A gap of more than 3 hours starts a new night.",
          [("Fell asleep", "t:apple"), ("Woke up", "t:apple"), "Asleep (h)", "Awake (min)", "Core (min)", "Deep (min)", "REM (min)",
           "Unspecified (min)"])
def nights(src):
    for f in src.files(SEC):
        night, end = None, 0
        for a, b, v in src.query(f, """select s.start_date, s.end_date, c.value from samples s
                join category_samples c on c.data_id = s.data_id where s.data_type = 63 and c.value in (1,2,3,4,5)
                order by s.start_date"""):
            if night is None or a - end > 3 * 3600:
                if night:
                    yield _night(night, end)
                night, end = {"a": a}, b
            night[v] = night.get(v, 0) + (b - a) / 60
            end = max(end, b)
        if night:
            yield _night(night, end)


def _night(n, end):
    g = {k: round(n.get(k, 0), 1) for k in range(1, 6)}
    return n["a"], end, round((g[1] + g[3] + g[4] + g[5]) / 60, 2), g[2], g[3], g[4], g[5], g[1]


@artifact("health_stand", CAT, "Stand hours", "Hours in which the watch recorded standing, or being idle.",
          [("Hour", "t:apple"), "Result"], search=False)
def stand(src):
    for f in src.files(SEC):
        for a, v in src.query(f, """select s.start_date, c.value from samples s join category_samples c on c.data_id = s.data_id
                                    where s.data_type = 70 order by s.start_date"""):
            yield a, "Stood" if v == 0 else "Idle"


@artifact("health_worn", CAT, "Watch worn", "Periods the watch was on the wrist, from the hourly stand records. Gaps are times it was off.",
          [("Put on", "t:apple"), ("Last hour worn", "t:apple"), "Hours worn", "Hours off afterwards"])
def worn(src):
    for f in src.files(SEC):
        a = b = None
        for t, in src.query(f, "select start_date from samples where data_type = 70 order by start_date"):
            if b is not None and t - b > 3601:
                yield a, b, round((b - a) / 3600) + 1, round((t - b) / 3600) - 1
                a = None
            a, b = (t if a is None else a), t
        if a is not None:
            yield a, b, round((b - a) / 3600) + 1, None


@artifact("health_workouts", CAT, "Workouts", "Recorded workouts with their totals.",
          [("Start", "t:apple"), ("End", "t:apple"), "Activity", "Place", "Minutes", "Distance (km)", "Active energy (kcal)",
           "Resting energy (kcal)", "Average heart rate", "Max heart rate", "Source", "Recorded by"], timeline="Workout detail")
def workouts(src):
    prov = _sources(src)
    for f in src.files(SEC):
        stats = {}
        for wa, t, q, hi in src.query(f, "select workout_activity_id, data_type, quantity, max from workout_statistics"):
            stats.setdefault(wa, {})[t] = (q or 0, hi or 0)
        for rid, act, a, b, dur, place, p in src.query(f, """select wa.ROWID, wa.activity_type, wa.start_date, wa.end_date, wa.duration,
                wa.location_type, o.provenance from workout_activities wa left join objects o on o.data_id = wa.owner_id
                order by wa.start_date"""):
            s, n = stats.get(rid, {}), prov.get(p, ("", "", "", ""))
            km = sum(s.get(k, (0, 0))[0] for k in (8, 83)) / 1000
            hr = s.get(5, (0, 0))
            yield (a, b, ACTIVITIES.get(act, f"Type {act}"), {1: "Indoor", 2: "Outdoor", 3: "Outdoor"}.get(place, "") if place != 1 else "",
                   round((dur or b - a) / 60, 1), round(km, 2) or None, round(s.get(10, (0, 0))[0], 1) or None,
                   round(s.get(9, (0, 0))[0], 1) or None, round(hr[0] * 60) or None, round(hr[1] * 60) or None, n[0], n[1])


sql("health_route_points", "Location", "Workout GPS points", "Every GPS point recorded during workouts.", SEC,
    """select timestamp, latitude, longitude, altitude, speed * 3.6, course, horizontal_accuracy, series_identifier
       from location_series_data order by timestamp""",
    [("Time", "t:apple"), "Latitude", "Longitude", "Altitude (m)", "Speed (km/h)", "Course", "Accuracy (m)", "Route"], search=False)

sql("health_awards", CAT, "Fitness awards", "Awards earned in the Fitness app.", SEC,
    """select created_date, earned_date, template_unique_name, value_in_canonical_unit, value_canonical_unit
       from ACHAchievementsPlugin_earned_instances order by created_date""",
    [("Recorded", "t:apple"), "Earned on", "Award", "Value", "Unit"])


@artifact("health_devices", "Device & system", "Phones and watches over time",
          "Which devices and iOS versions wrote Health data, and when. Shows earlier phones, watches and update dates.",
          [("First data", "t:apple"), ("Last data", "t:apple"), "Device", "iOS / watchOS version", "Build", "Samples"], timeline="Device history")
def devices(src):
    for f in src.files(SEC):
        for r in src.query(f, """select min(o.creation_date), max(o.creation_date), p.origin_product_type, p.origin_major_version,
                p.origin_minor_version, p.origin_patch_version, p.origin_build, count(*) from objects o
                join data_provenances p on p.ROWID = o.provenance where o.creation_date > 0 and p.origin_product_type not in
                ('UnknownDevice', 'iPhone0,0') group by p.origin_product_type, p.origin_build order by 1"""):
            ver = ".".join(str(x) for x in r[3:6] if x is not None).removesuffix(".0") if r[3] else ""
            yield r[0], r[1], r[2], ver, r[6], r[7]


sql("health_source_devices", CAT, "Health accessories", "Devices that delivered Health data, such as watches, scales and headphones.", META,
    "select creation_date, name, manufacturer, model, hardware, software, firmware, localIdentifier from source_devices",
    [("Added", "t:apple"), "Name", "Maker", "Model", "Hardware", "Software", "Firmware", "Identifier"])
sql("health_sources", CAT, "Apps writing to Health", "Apps and devices allowed to add Health data.", META,
    "select mod_date, name, product_type, case when deleted then 'yes' else '' end from sources order by mod_date desc",
    [("Changed", "t:apple"), "Source", "Device", "Removed"])


@artifact("health_other", CAT, "Other health records", "Record types without their own table, counted by type. The raw values are in the database explorer.",
          [("First", "t:apple"), ("Last", "t:apple"), "Type", "Type code", "Records"], search=False)
def other(src):
    done = set(UNITS) | {63, 70}
    for f in src.files(SEC):
        for t, n, a, b in src.query(f, "select data_type, count(*), min(start_date), max(end_date) from samples group by 1"):
            if t not in done:
                yield a, b, TYPES.get(t, "Not identified"), t, n
