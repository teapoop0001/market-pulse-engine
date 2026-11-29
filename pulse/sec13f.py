"""The SEC's own Form 13F data sets: every institutional manager's holdings, one file per quarter of filings
(www.sec.gov/data-research/sec-markets-data/form-13f-data-sets, ~90 MB zips). Used by holders2 for the holder history
of every stock and ETF without per-ticker web requests.

sec.gov requires a contact e-mail in the User-Agent; it is read from the private config (email.sec_contact, approved by
the user 2026-11-28) and never leaves the PC. The zips and the compact database live outside the Google Drive folder
(%LOCALAPPDATA%/MarketPulse/sec13f). For each security and quarter only the 200 largest positions are kept.

    python -m pulse.sec13f          download / index any new quarterly files"""
import csv
import io
import os
import re
import sqlite3
import time
import urllib.request
import zipfile
from pathlib import Path

from .util import log

SEC = "https://www.sec.gov"
PAGE = SEC + "/data-research/sec-markets-data/form-13f-data-sets"
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "MarketPulse" / "sec13f"
DB = HOME / "sec13f.db"
KEEP = 200
MONTHS = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def _ua(cfg: dict) -> str:
    mail = ((cfg or {}).get("email") or {}).get("sec_contact")
    if not mail:
        raise RuntimeError("no email.sec_contact in config - SEC downloads need a contact e-mail")
    return f"MarketPulse/2.0 {mail}"


def _get(url: str, ua: str, timeout: int = 600) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def connect() -> sqlite3.Connection:
    HOME.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("CREATE TABLE IF NOT EXISTS files (name TEXT PRIMARY KEY, indexed TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS filings (accession TEXT PRIMARY KEY, cik TEXT, name TEXT, period TEXT, filed TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS top (period TEXT, cusip TEXT, cik TEXT, name TEXT, report TEXT, value REAL, shares REAL)")
    con.execute("CREATE INDEX IF NOT EXISTS top_pc ON top (period, cusip)")
    return con


def _period(s: str) -> str | None:
    """'30-JUN-2026' -> '2026Q2'"""
    m = re.match(r"(\d{1,2})-([A-Z]{3})-(\d{4})", (s or "").upper())
    if not m:
        return None
    return f"{m.group(3)}Q{(MONTHS[m.group(2)] - 1) // 3 + 1}"


def _rows(z: zipfile.ZipFile, name: str):
    member = next(n for n in z.namelist() if n.upper().endswith(name))
    with z.open(member) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", errors="replace"), delimiter="\t")


def index_zip(con: sqlite3.Connection, path: Path) -> None:
    """Fold one quarterly file into the database: each manager's newest original 13F-HR per period, then the 200
    largest share positions per security and period (common/ETF shares only: no options, no principal amounts)."""
    z = zipfile.ZipFile(path)
    names = {r["ACCESSION_NUMBER"]: r.get("FILINGMANAGER_NAME", "") for r in _rows(z, "COVERPAGE.TSV")}
    keep = {}
    for r in _rows(z, "SUBMISSION.TSV"):
        if r.get("SUBMISSIONTYPE") != "13F-HR":
            continue
        p = _period(r.get("PERIODOFREPORT"))
        if not p:
            continue
        acc = r["ACCESSION_NUMBER"]
        con.execute("INSERT OR REPLACE INTO filings VALUES (?,?,?,?,?)", (acc, r["CIK"], names.get(acc, ""), p, r.get("FILING_DATE", "")))
        keep[acc] = (r["CIK"], names.get(acc, ""), p, r.get("FILING_DATE", ""))
    # newest filing per manager and period wins (later originals restate earlier ones)
    best = {}
    for acc, (cik, nm, p, filed) in keep.items():
        k = (cik, p)
        if k not in best or filed > best[k][1]:
            best[k] = (acc, filed)
    use = {acc for acc, _ in best.values()}
    con.execute("DROP TABLE IF EXISTS raw")
    con.execute("CREATE TEMP TABLE raw (period TEXT, cusip TEXT, cik TEXT, name TEXT, report TEXT, value REAL, shares REAL)")
    batch = []
    for r in _rows(z, "INFOTABLE.TSV"):
        acc = r["ACCESSION_NUMBER"]
        if acc not in use or (r.get("PUTCALL") or "").strip() or (r.get("SSHPRNAMTTYPE") or "SH").strip().upper() != "SH":
            continue
        cik, nm, p, filed = keep[acc]
        try:
            batch.append((p, r["CUSIP"].strip().upper(), cik, nm, filed, float(r.get("VALUE") or 0), float(r.get("SSHPRNAMT") or 0)))
        except ValueError:
            continue
        if len(batch) >= 50000:
            con.executemany("INSERT INTO raw VALUES (?,?,?,?,?,?,?)", batch)
            batch = []
    if batch:
        con.executemany("INSERT INTO raw VALUES (?,?,?,?,?,?,?)", batch)
    periods = [r[0] for r in con.execute("SELECT DISTINCT period FROM raw")]
    for p in periods:   # replace what we had for these periods with the merged, newest data
        con.execute("""INSERT INTO raw SELECT period, cusip, cik, name, report, value, shares FROM top
                       WHERE period = ? AND cik NOT IN (SELECT DISTINCT cik FROM raw WHERE period = ?)""", (p, p))
        con.execute("DELETE FROM top WHERE period = ?", (p,))
    con.execute(f"""INSERT INTO top SELECT period, cusip, cik, name, report, value, shares FROM (
                      SELECT period, cusip, cik, MAX(name) AS name, MAX(report) AS report, SUM(value) AS value, SUM(shares) AS shares,
                             ROW_NUMBER() OVER (PARTITION BY period, cusip ORDER BY SUM(shares) DESC) AS rk
                      FROM raw GROUP BY period, cusip, cik) WHERE rk <= {KEEP}""")
    con.execute("DROP TABLE raw")
    con.execute("INSERT OR REPLACE INTO files VALUES (?, datetime('now'))", (path.name,))
    con.commit()
    log(f"sec13f: indexed {path.name} ({', '.join(sorted(periods))})")


def update(cfg: dict, max_files: int = 5) -> list[str]:
    """Download and index the newest quarterly files not yet indexed. Returns the periods now available."""
    ua = _ua(cfg)
    con = connect()
    html = _get(PAGE, ua, timeout=60).decode("utf-8", "replace")
    links = re.findall(r'href="(/files/[^"]*form-13f-data-sets/[^"]+\.zip)"', html)[:max_files]
    done = {r[0] for r in con.execute("SELECT name FROM files")}
    for link in reversed(links):                       # oldest first, so newer files overwrite restated periods
        name = link.rsplit("/", 1)[1]
        if name in done:
            continue
        dest = HOME / name
        if not dest.exists():
            log(f"sec13f: downloading {name}")
            dest.write_bytes(_get(SEC + link, ua))
            time.sleep(1)
        index_zip(con, dest)
    return [r[0] for r in con.execute("SELECT DISTINCT period FROM top ORDER BY period DESC")]


def quarter(cusip: str, period: str) -> list | None:
    """[[name, cik, report date, value $, shares], ...] largest first, or None if this period isn't in the SEC data."""
    if not DB.exists():
        return None
    con = sqlite3.connect(DB)
    try:
        # a period only counts when it is essentially complete (each file also carries a few late filings for old
        # periods); ~8,000+ managers file every quarter now
        n = con.execute("SELECT COUNT(DISTINCT cik) FROM filings WHERE period = ?", (period,)).fetchone()[0]
        if n < 5000:
            return None
        rows = con.execute("SELECT name, cik, report, value, shares FROM top WHERE period = ? AND cusip = ? ORDER BY shares DESC",
                           (period, cusip.upper())).fetchall()
        rows = [list(r) for r in rows]
        # drop filer typos: a position whose value / shares is far from what everyone else's implies (e.g. one 2026 filing
        # listed 7 billion NVDA shares)
        px = sorted(r[3] / r[4] for r in rows if r[3] and r[4])
        if len(px) >= 5:
            mid = px[len(px) // 2]
            rows = [r for r in rows if r[4] and r[3] and mid / 5 < r[3] / r[4] < mid * 5]
        return rows
    finally:
        con.close()


if __name__ == "__main__":
    import json
    from . import ROOT
    print(update(json.loads((ROOT / "config.json").read_text(encoding="utf-8"))))
