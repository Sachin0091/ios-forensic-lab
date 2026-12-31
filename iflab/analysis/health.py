"""Movement & activity from the Health database (steps, distance, floors, energy...).
Note: iOS never stores raw gyroscope/accelerometer readings - only these derived metrics."""
import math

from .common import APPLE_EPOCH, Ctx, open_ro

# Health data type codes. Checked against the value ranges and durations found in real databases.
TYPES = {2: "Height", 3: "Weight", 5: "Heart rate", 7: "Steps", 8: "Walking + running distance", 9: "Resting energy",
         10: "Active energy", 12: "Flights climbed", 61: "Respiratory rate", 63: "Sleep", 67: "Move goal", 70: "Stand hours",
         75: "Exercise minutes", 76: "Daily activity summary", 79: "Workout", 83: "Cycling distance", 87: "Water",
         102: "Workout route", 104: "Stand goal", 105: "Exercise goal", 118: "Resting heart rate", 119: "Heartbeat series",
         124: "Cardio fitness (VO2 max)", 137: "Walking heart rate average", 139: "Heart rate variability",
         172: "Environmental sound", 173: "Headphone audio level", 182: "Walking double support time",
         183: "Six-minute walk distance", 186: "Stand time", 187: "Walking speed", 188: "Walking step length",
         194: "Walking asymmetry", 195: "Stair climbing speed", 196: "Stair descent speed", 197: "Sleep goal",
         198: "Sleep schedule", 249: "Walking steadiness", 272: "Time in daylight", 286: "Physical effort"}
# code: (factor from the stored value, unit shown)
UNITS = {2: (100, "cm"), 3: (1, "kg"), 5: (60, "bpm"), 7: (1, "steps"), 8: (1, "m"), 9: (1, "kcal"), 10: (1, "kcal"), 12: (1, "floors"),
         61: (60, "breaths/min"), 75: (1, "min"), 83: (1, "m"), 87: (1, "ml"), 118: (1, "bpm"), 124: (1, "ml/kg/min"),
         137: (1, "bpm"), 139: (1, "ms"), 172: (1, "dB"), 173: (1, "dB"), 182: (100, "%"), 183: (1, "m"), 186: (1, "min"),
         187: (3.6, "km/h"), 188: (100, "cm"), 194: (100, "%"), 195: (1, "m/s"), 196: (1, "m/s"), 249: (100, "%"),
         272: (1, "min"), 286: (1, "MET")}

# HKWorkoutActivityType raw values
ACTIVITIES = {
    1: "American football", 2: "Archery", 4: "Badminton", 5: "Baseball", 6: "Basketball", 7: "Bowling",
    8: "Boxing", 9: "Climbing", 10: "Cricket", 11: "Cross training", 13: "Cycling", 14: "Dance",
    16: "Elliptical", 20: "Functional strength", 21: "Golf", 24: "Hiking", 28: "Martial arts",
    29: "Mind & body", 35: "Rowing", 37: "Running", 41: "Soccer", 44: "Stair climbing", 46: "Swimming",
    47: "Table tennis", 48: "Tennis", 50: "Strength training", 52: "Walking", 57: "Yoga", 58: "Barre",
    59: "Core training", 60: "Cross-country skiing", 61: "Downhill skiing", 62: "Flexibility", 63: "HIIT",
    64: "Jump rope", 65: "Kickboxing", 66: "Pilates", 67: "Snowboarding", 68: "Stairs", 70: "Wheelchair walk",
    71: "Wheelchair run", 72: "Tai chi", 73: "Mixed cardio", 74: "Hand cycling", 77: "Cardio dance",
    79: "Pickleball", 80: "Cooldown", 82: "Multisport", 3000: "Other"}


def _km(points) -> float:
    """Path length in km (haversine), ignoring GPS jumps > 2 km between fixes."""
    total = 0.0
    for (la1, lo1), (la2, lo2) in zip(points, points[1:]):
        p1, p2 = math.radians(la1), math.radians(la2)
        dp, dl = p2 - p1, math.radians(lo2 - lo1)
        a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        d = 2 * 6371.0 * math.asin(math.sqrt(min(1.0, a)))
        if d < 2:
            total += d
    return total


def workouts_and_routes(ctx: Ctx, c):
    """Workouts (type, time, distance) and their GPS routes (location_series_data)."""
    workouts = []
    try:
        # distance in metres: workout_statistics (8 = walk/run, 83 = cycling); else workouts.total_distance (km)
        q = """select w.data_id, wa.activity_type, wa.start_date, wa.end_date, wa.duration,
                      coalesce((select sum(quantity) from workout_statistics ws
                                where ws.workout_activity_id = wa.ROWID and ws.data_type in (8, 83)),
                               w.total_distance * 1000, 0)
               from workouts w join workout_activities wa on wa.owner_id = w.data_id
               where wa.is_primary_activity = 1 or wa.parent_activity_id is null group by w.data_id"""
        workouts = c.execute(q).fetchall()
    except Exception:
        try:  # older iOS: activity type lives on the workouts table
            workouts = c.execute("""select w.data_id, w.activity_type, s.start_date, s.end_date,
                                    s.end_date - s.start_date, w.total_distance
                                    from workouts w join samples s on s.data_id = w.data_id""").fetchall()
        except Exception as e:
            ctx.log(f"   workouts: {e}")
    wrows = []
    for wid, act, start, end, dur, dist in workouts:
        ts, day = ctx.local(start, "apple")
        te, _ = ctx.local(end, "apple")
        wrows.append([wid, ACTIVITIES.get(act, f"Workout type {act}"), ts, te, day, round((dur or 0) / 60, 1),
                      round((dist or 0) / 1000, 2), None, start or 0, end or 0])

    try:
        series = c.execute("""select ds.hfd_key, s.start_date, s.end_date from data_series ds
                              join samples s on s.data_id = ds.data_id
                              where ds.hfd_key in (select distinct series_identifier from location_series_data)
                              order by s.start_date""").fetchall()
    except Exception:
        series = []
    n_points = 0
    for key, s_start, s_end in series:
        pts = c.execute("""select timestamp, latitude, longitude, altitude, speed, horizontal_accuracy
                           from location_series_data where series_identifier = ? order by timestamp""",
                        (key,)).fetchall()
        # drop invalid fixes (0,0 or poor accuracy)
        pts = [p for p in pts if (p[1] or p[2]) and -90 <= p[1] <= 90 and -180 <= p[2] <= 180
               and (p[5] is None or p[5] < 200)]
        if not pts:
            continue
        t0, t1 = pts[0][0], pts[-1][0]
        match = next((w for w in wrows if w[8] - 600 <= t0 <= w[9] + 600), None)
        activity = match[1] if match else "Route"
        ts, day = ctx.local(t0, "apple")
        te, _ = ctx.local(t1, "apple")
        lats, lons = [p[1] for p in pts], [p[2] for p in pts]
        km = _km([(p[1], p[2]) for p in pts])
        ctx.con.execute("insert into routes values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (key, match[0] if match else None, activity, ts, te, day, len(pts), round(km, 2),
                         round((t1 - t0) / 60, 1), min(lats), min(lons), max(lats), max(lons), "Health workout route"))
        ctx.con.executemany("insert into route_points values (?,?,?,?,?,?,?)",
                            [(key, ctx.local(p[0], "apple")[0], p[1], p[2], p[3], p[4], p[5]) for p in pts])
        if match:
            match[7] = key
        n_points += len(pts)
    ctx.con.executemany("insert into workouts values (?,?,?,?,?,?,?,?)", [w[:8] for w in wrows])
    ctx.log(f"   {len(wrows)} workouts, {len(series)} GPS routes ({n_points:,} points)")


def run(ctx: Ctx):
    sec = ctx.path("HealthDomain", "Health/healthdb_secure.sqlite")
    meta = ctx.path("HealthDomain", "Health/healthdb.sqlite")
    if not sec:
        ctx.log("   Health database not in backup (backup must be encrypted to include Health)")
        return
    c = open_ro(sec)
    workouts_and_routes(ctx, c)
    for dt, n, a, b in c.execute(
            f"select data_type, count(*), date(min(start_date)+{APPLE_EPOCH},'unixepoch'),"
            f" date(max(end_date)+{APPLE_EPOCH},'unixepoch') from samples group by data_type"):
        ctx.con.execute("insert into health_types values (?,?,?,?)", (TYPES.get(dt, f"type {dt}"), n, a, b))
    if meta:
        try:
            for (name,) in open_ro(meta).execute("select distinct name from sources where name is not null"):
                ctx.con.execute("insert into health_sources values (?)", (name,))
        except Exception:
            pass
    daily = {}
    q = """select s.start_date, s.data_type, q.quantity from samples s
            join quantity_samples q on q.data_id = s.data_id where s.data_type in (7,8,10,12,75,83)"""
    for start, dt, v in c.execute(q):
        _, day = ctx.local(start, "apple")
        if day:
            d = daily.setdefault(day, {})
            d[dt] = d.get(dt, 0) + (v or 0)
    ctx.con.executemany("insert into health_daily values (?,?,?,?,?,?,?)", [
        (day, round(r.get(7, 0)), round(r.get(8, 0) / 1000, 2), round(r.get(12, 0)), round(r.get(10, 0)),
         round(r.get(75, 0)), round(r.get(83, 0) / 1000, 2)) for day, r in sorted(daily.items())])
    ctx.log(f"   Health: {len(daily)} days of movement data")
