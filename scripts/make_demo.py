#!/usr/bin/env python3
"""Create a case full of made-up data, for screenshots and UI work:  python scripts/make_demo.py <data folder>"""
import json
import os
import random
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

os.environ["IFLAB_DATA"] = sys.argv[1]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from iflab import cases, custody          # noqa: E402
from iflab.analysis.common import SCHEMA  # noqa: E402

rnd = random.Random(7)
APPS = ["Mail Demo", "Chat Demo", "Maps Demo", "Camera Demo", "Bank Demo", "Music Demo", "News Demo", "Notes Demo"]
c = cases.create("Demo phone", "Examiner A", "", "import", device_name="Demo iPhone", ios="27.3", product_type="iPhone17,2",
                 timezone="UTC")
con = sqlite3.connect(c.db_path)
con.executescript(SCHEMA)
t0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=59)
busy = [1, 0, 0, 0, 0, 1, 4, 9, 12, 10, 8, 9, 14, 11, 8, 9, 10, 15, 19, 22, 24, 18, 9, 4]


def many(table, rows):
    con.executemany(f"insert into {table} values ({','.join('?' * len(rows[0]))})", rows)


events, calls, daily, app_daily = [], [], [], []
for i in range(60):
    day = t0 + timedelta(days=i)
    d, n_calls = day.strftime("%Y-%m-%d"), 0
    level = (0.55 if day.weekday() > 4 else 1) * rnd.uniform(0.5, 1.4)
    for h in range(24):
        for _ in range(int(busy[h] * level * rnd.uniform(0.3, 1.5))):
            ts = (day + timedelta(hours=h, minutes=rnd.randrange(60))).strftime("%Y-%m-%d %H:%M:%S")
            events.append((ts, d, "App", rnd.choice(APPS), "opened", "synthetic"))
            if rnd.random() < 0.04:
                n_calls += 1
                calls.append((ts, d, f"+1555555{rnd.randrange(100, 199):04d}", rnd.randrange(0, 900), "Phone", ""))
    daily.append((d, n_calls, n_calls * 3, 4, 9, 7, 12, 90, rnd.randrange(2000, 12000), 5.1, 1, 300, 7, 9, 210))
    app_daily += [(d, a, rnd.randrange(40), rnd.randrange(12), 1, rnd.randrange(9), 20, 25) for a in APPS]
many("events", events)
many("calls", calls)
many("daily", daily)
many("app_daily", app_daily)
last = daily[-1][0]
many("findings", [("warning", "2 apps can use your location at any time", "Maps Demo, News Demo", "permissions"),
                  ("good", "No known spyware indicators found", "Checked against public indicator lists.", "scan"),
                  ("good", "Backup was encrypted", "Health, keychain and call history are included.", "backup"),
                  ("info", "14 crash logs", "None are linked to known exploits.", "crashes")])
many("kv", [("scan", "alerts", "0"), ("setup", "first_use_estimate", daily[0][0])])
for table, n in (("apps", 48), ("messages", 320), ("files", 9100), ("photos", 860), ("sessions", 640), ("web_history", 410),
                 ("keychain", 700), ("wifi", 38), ("notes", 52), ("crashes", 14), ("recovered", 233), ("interactions", 1500)):
    cols = [r[1] for r in con.execute(f"pragma table_info({table})")]
    fill = {"bundle": "com.example.app", "file_id": "f", "uuid": "u", "day": last, "ts": last + " 12:00:00", "name": "Item", "app": "Chat Demo", "text": "synthetic"}
    many(table, [tuple(k if col == "id" else f"{fill[col]} {k}" if col in ("name", "bundle", "file_id", "uuid") else fill.get(col, 0) for col in cols) for k in range(n)])
many("people", [(f"p{k}", f"Person {k}", 1, "", 60 - k, 5, 3, 3, 2, 2, "", "", last, 80 - k) for k in range(60)])
many("routes", [(k, k, "Walking", last + " 08:00:00", last, last, 10, 2.4, 30, 0, 0, 0, 0, "") for k in range(3)])
con.commit()
con.close()
c.meta.update(analyzed=True, stats={"events": len(events)})
c.save()
custody.custody(c, "analyzed", "synthetic demo data")
print(json.dumps({"case": c.id}))
