"""SQLite archive: every story, SEC filing, outlook snapshot and tracked company plan, kept forever."""
import json
import os
import sqlite3

from . import DATA, DBDIR
from .util import iso, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles(
  url TEXT PRIMARY KEY, title TEXT, source TEXT, theme TEXT, origin TEXT,
  published TEXT, fetched TEXT, summary TEXT, tickers TEXT);
CREATE INDEX IF NOT EXISTS ix_articles_pub ON articles(published);
CREATE TABLE IF NOT EXISTS filings(
  accession TEXT PRIMARY KEY, ticker TEXT, form TEXT, filed TEXT, description TEXT, url TEXT, fetched TEXT);
CREATE INDEX IF NOT EXISTS ix_filings_filed ON filings(filed);
CREATE TABLE IF NOT EXISTS outlook(ticker TEXT, date TEXT, data TEXT, PRIMARY KEY(ticker, date));
CREATE TABLE IF NOT EXISTS plans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ticker TEXT, plan TEXT, target TEXT, category TEXT, basis TEXT,
  status TEXT, first_seen TEXT, updated TEXT, source_url TEXT, evidence TEXT);
CREATE TABLE IF NOT EXISTS plan_events(plan_id INTEGER, date TEXT, status TEXT, note TEXT, source_url TEXT);
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
"""


def connect() -> sqlite3.Connection:
    DBDIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DBDIR / "pulse.db", timeout=60)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def backup_daily(con, force: bool = False) -> bool:
    """Once a day: a consistent snapshot of the databases into data/db-backup/ (the Google Drive folder). Written with
    SQLite's backup API to a temp file, checked, then swapped in, so Drive only ever sees a finished copy."""
    import time
    last = get_state(con, "db_backup_at") or 0
    if not force and time.time() - last < 20 * 3600:
        return False
    if DBDIR == DATA:                                  # the cloud: nothing to back up into Drive
        return False
    out = DATA / "db-backup"
    out.mkdir(parents=True, exist_ok=True)
    ok = True
    for name, src in (("pulse.db", con), ("history.db", None)):
        tmp = out / (name + ".tmp")
        try:
            tmp.unlink(missing_ok=True)
            s = src or (sqlite3.connect(DBDIR / name, timeout=60) if (DBDIR / name).exists() else None)
            if s is None:
                continue
            d = sqlite3.connect(tmp)
            s.backup(d)
            good = d.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            d.close()
            if src is None:
                s.close()
            if good:
                os.replace(tmp, out / name)
            else:
                ok = False; tmp.unlink(missing_ok=True)
        except Exception as e:  # noqa: BLE001
            ok = False
            from .util import log
            log(f"db backup: {name} failed: {e}")
    if ok:
        set_state(con, "db_backup_at", time.time())
    return ok


def get_state(con, k, default=None):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def set_state(con, k, v):
    con.execute("INSERT OR REPLACE INTO state(k, v) VALUES(?, ?)", (k, json.dumps(v)))
    con.commit()


def add_articles(con, items: list[dict]) -> int:
    now = iso(utcnow())
    n = 0
    for a in items:
        cur = con.execute(
            "INSERT OR IGNORE INTO articles(url,title,source,theme,origin,published,fetched,summary,tickers) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (a["link"], a["title"], a["source"], a["theme"], a["origin"], iso(a.get("published")) or now, now,
             a.get("summary", ""), ",".join(a.get("tickers", []))))
        n += cur.rowcount
    con.commit()
    return n


def articles_since(con, since_iso: str, theme: str | None = None):
    q = "SELECT * FROM articles WHERE published >= ?"
    args = [since_iso]
    if theme:
        q += " AND theme = ?"
        args.append(theme)
    return [dict(r) for r in con.execute(q + " ORDER BY published DESC", args)]


def add_filings(con, items: list[dict]) -> int:
    now = iso(utcnow())
    n = 0
    for f in items:
        cur = con.execute("INSERT OR IGNORE INTO filings VALUES(?,?,?,?,?,?,?)",
                          (f["accession"], f["ticker"], f["form"], f["filed"], f["description"], f["url"], now))
        n += cur.rowcount
    con.commit()
    return n
