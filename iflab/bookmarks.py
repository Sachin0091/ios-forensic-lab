"""Examiner bookmarks / tags with notes. Kept in <case>/bookmarks.db (outside case.db, so re-running the
analysis never loses them). Each bookmark points at an artifact by (kind, ref) and carries a link to view it."""
import sqlite3
import time

TAGS = ["Evidence", "Of interest", "Follow up", "Suspicious", "Benign"]
SCHEMA = """CREATE TABLE IF NOT EXISTS bookmarks(id INTEGER PRIMARY KEY, kind TEXT, ref TEXT, title TEXT, ts TEXT,
            link TEXT, tag TEXT, note TEXT, created TEXT, UNIQUE(kind, ref))"""


def _db(case) -> sqlite3.Connection:
    con = sqlite3.connect(case.path / "bookmarks.db")
    con.row_factory = sqlite3.Row
    con.execute(SCHEMA)
    return con


def toggle(case, kind: str, ref: str, title: str = "", ts: str = "", link: str = "", tag: str = "Of interest") -> bool:
    con = _db(case)
    with con:
        if con.execute("select 1 from bookmarks where kind=? and ref=?", (kind, ref)).fetchone():
            con.execute("delete from bookmarks where kind=? and ref=?", (kind, ref))
            return False
        con.execute("insert into bookmarks(kind, ref, title, ts, link, tag, note, created) values (?,?,?,?,?,?,?,?)",
                    (kind, ref, title[:300], ts, link, tag, "", time.strftime("%Y-%m-%d %H:%M:%S")))
        return True


def update(case, bid: int, tag: str, note: str):
    con = _db(case)
    with con:
        con.execute("update bookmarks set tag=?, note=? where id=?", (tag[:40], note[:4000], bid))


def delete(case, bid: int):
    con = _db(case)
    with con:
        con.execute("delete from bookmarks where id=?", (bid,))


def all(case, tag: str = "") -> list:
    if not (case.path / "bookmarks.db").exists():
        return []
    con = _db(case)
    q = "select * from bookmarks" + (" where tag=?" if tag else "") + " order by ts, created"
    return con.execute(q, (tag,) if tag else ()).fetchall()


def keys(case) -> set:
    if not (case.path / "bookmarks.db").exists():
        return set()
    return {(r[0], r[1]) for r in _db(case).execute("select kind, ref from bookmarks")}
