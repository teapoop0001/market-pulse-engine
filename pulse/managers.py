"""Institutions on the Invest search: look up any 13F filer (Berkshire Hathaway, Bridgewater, a pension fund, a bank)
and see everything it holds, what it bought and what it sold last quarter.

Source: the SEC's own quarterly Form 13F data sets, already downloaded for pulse/sec13f.py
(%LOCALAPPDATA%/MarketPulse/sec13f/*.zip). Unlike sec13f's database (the 200 biggest holders of each security), this
reads every position of every manager, so a small fund's whole portfolio is there.

For each manager: its newest original 13F-HR for the latest quarter most managers have filed, compared with its filing
for the quarter before. Shares only (no options, no bond principal amounts), positions in the same security added
together. A position is "new" (none last quarter), "added" / "trimmed" (shares up / down more than 1%), or "held";
positions it had last quarter and not now are "sold out". Rebuilt only when a new quarterly file has been indexed.

Output: its own small site (data/institutions-site -> GitHub repo market-pulse-13f -> GitHub Pages), pushed as normal
commits only when a new quarter is built, because the app site is re-uploaded whole on every publish and this is ~95 MB:
  index.json   every manager [cik, name, $ value, positions, state, top ticker], biggest first, loaded on a search;
  m/<cik>.json one manager's portfolio (biggest 250 positions, buys, sells, sold out), loaded when it's opened.
CLI: python market_pulse.py institutions [force]"""
import csv
import datetime as dt
import io
import json
import re
import sqlite3
import subprocess
import time
import zipfile
from pathlib import Path

from . import DATA, ROOT
from .sec13f import HOME, _period
from .util import log

OUT = DATA / "institutions-site"
REPO = "teapoop0001/market-pulse-13f"
WORK = HOME / "managers.db"
STAMP = DATA / "managers_built.json"
MAX_POS = 250          # positions kept per manager file (the rest are counted)
MAX_SOLD = 60


def _rows(z: zipfile.ZipFile, name: str):
    member = next(n for n in z.namelist() if n.upper().endswith(name))
    with z.open(member) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", errors="replace"), delimiter="\t")


def _prev(p: str) -> str:
    y, q = int(p[:4]), int(p[5])
    return f"{y - 1}Q4" if q == 1 else f"{y}Q{q - 1}"


SMALL = {"of", "and", "the", "for", "in", "on", "at", "a", "an", "&"}
KEEP_UP = {"LLC", "LP", "LLP", "L.P.", "L.L.C.", "N.A.", "NA", "PLC", "AG", "SA", "S.A.", "AB", "ASA", "NV", "N.V.", "USA", "US", "U.S.",
           "UBS", "BNY", "JPMORGAN", "FMR", "TIAA", "CIBC", "RBC", "BMO", "HSBC", "AXA", "DWS", "PNC", "SEI", "ETF", "II", "III", "IV",
           "LTD", "AQR", "MFS", "PGIM", "TD", "BNP", "KBC", "CPP", "UK", "AMP", "MML", "NFJ", "PIMCO"}


def nice(name: str) -> str:
    """Manager names arrive in capitals ('BERKSHIRE HATHAWAY INC'); mixed-case names are kept as filed."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    if not name or name != name.upper():
        return name
    out = []
    for i, w in enumerate(name.split(" ")):
        if w in KEEP_UP or (len(w) <= 3 and not re.search(r"[AEIOUY]", w) and w.isalpha()):
            out.append(w if w not in ("LTD",) else "Ltd")
        elif i and w.lower() in SMALL:
            out.append(w.lower())
        else:
            out.append("-".join(p[:1] + p[1:].lower() for p in w.split("-")))
    return " ".join(out).replace("Inc.", "Inc.").replace(" Co.", " Co.")


def _filings(zips: list[Path]) -> tuple[dict, dict]:
    """{(cik, period): (accession, filed, zip)} newest original 13F-HR, and {accession: (name, state, total value, entries)}."""
    best, meta = {}, {}
    for zp in zips:
        z = zipfile.ZipFile(zp)
        cover = {}
        for r in _rows(z, "COVERPAGE.TSV"):
            if (r.get("ISAMENDMENT") or "").upper() in ("Y", "TRUE", "1"):
                continue
            cover[r["ACCESSION_NUMBER"]] = (r.get("FILINGMANAGER_NAME") or "", (r.get("FILINGMANAGER_STATEORCOUNTRY") or "").upper())
        summ = {r["ACCESSION_NUMBER"]: (float(r.get("TABLEVALUETOTAL") or 0), int(float(r.get("TABLEENTRYTOTAL") or 0))) for r in _rows(z, "SUMMARYPAGE.TSV")}
        for r in _rows(z, "SUBMISSION.TSV"):
            acc = r["ACCESSION_NUMBER"]
            if r.get("SUBMISSIONTYPE") != "13F-HR" or acc not in cover:
                continue
            p = _period(r.get("PERIODOFREPORT"))
            if not p:
                continue
            filed = _iso(r.get("FILING_DATE"))
            k = (r["CIK"].lstrip("0") or "0", p)
            if k not in best or filed > best[k][1]:
                best[k] = (acc, filed, zp)
            meta[acc] = cover[acc] + summ.get(acc, (0.0, 0))
    return best, meta


def _iso(s: str) -> str:
    try:
        return dt.datetime.strptime((s or "").strip().upper(), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return s or ""


def _ticker_map() -> dict:
    """CUSIP -> ticker, from the 13F filings already cached for the holder lists (pulse/holders2.cusip_map)."""
    from .holders2 import cusip_map
    out: dict = {}
    for t, c in cusip_map().items():
        c = (c or "").upper()
        if c and (c not in out or len(t) < len(out[c])):
            out[c] = t
    return out


def build(force: bool = False) -> int:
    zips = sorted(HOME.glob("*_form13f.zip"))
    if not zips:
        log("institutions: no SEC 13F files yet (pulse/sec13f.py downloads them)")
        return 0
    sig = [z.name for z in zips]
    if not force and STAMP.exists() and json.loads(STAMP.read_text(encoding="utf-8")).get("zips") == sig and (OUT / "index.json").exists():
        return 0
    t0 = time.time()
    best, meta = _filings(zips)
    counts: dict = {}
    for (_, p) in best:
        counts[p] = counts.get(p, 0) + 1
    q = max(p for p, n in counts.items() if n >= 3000)      # the latest quarter most managers have filed
    pq = _prev(q)
    QS = [q]                                                # the latest quarter and up to 4 before it: each holding's history
    while len(QS) < 5:
        QS.append(_prev(QS[-1]))
    want = {}                                               # accession -> (cik, quarter index in QS)
    for (cik, p), (acc, _, _) in best.items():
        if p == q:
            want[acc] = (cik, 0)
    ciks = {cik for cik, _ in want.values()}
    for (cik, p), (acc, _, _) in best.items():
        if p in QS[1:] and cik in ciks:
            want[acc] = (cik, QS.index(p))
    # every share position of those filings, through a scratch database (millions of rows)
    WORK.unlink(missing_ok=True)
    con = sqlite3.connect(WORK)
    con.execute("PRAGMA journal_mode=OFF"); con.execute("PRAGMA synchronous=OFF")
    con.execute("CREATE TABLE pos (cik TEXT, w INTEGER, cusip TEXT, issuer TEXT, value REAL, shares REAL)")
    zs = sorted({best[(cik, QS[w])][2] for cik, w in want.values()})
    for zp in zs:
        z = zipfile.ZipFile(zp)
        batch = []
        for r in _rows(z, "INFOTABLE.TSV"):
            a = want.get(r["ACCESSION_NUMBER"])
            if not a or (r.get("PUTCALL") or "").strip() or (r.get("SSHPRNAMTTYPE") or "SH").strip().upper() != "SH":
                continue
            try:
                batch.append((a[0], a[1], (r.get("CUSIP") or "").strip().upper(), (r.get("NAMEOFISSUER") or "").strip(),
                              float(r.get("VALUE") or 0), float(r.get("SSHPRNAMT") or 0)))
            except ValueError:
                continue
            if len(batch) >= 100000:
                con.executemany("INSERT INTO pos VALUES (?,?,?,?,?,?)", batch); batch = []
        if batch:
            con.executemany("INSERT INTO pos VALUES (?,?,?,?,?,?)", batch)
    con.execute("CREATE INDEX pos_c ON pos (cik)")
    con.commit()
    tick = _ticker_map()
    (OUT / "m").mkdir(parents=True, exist_ok=True)
    for f in (OUT / "m").glob("*.json"):
        f.unlink()
    index = []
    for cik in sorted(ciks):
        cur: dict = {}
        prev: dict = {}
        hist = [dict() for _ in QS]                          # shares per quarter, newest first
        for w, cusip, issuer, value, shares in con.execute("SELECT w, cusip, MAX(issuer), SUM(value), SUM(shares) FROM pos WHERE cik = ? GROUP BY w, cusip", (cik,)):
            if w == 0:
                cur[cusip] = (issuer, value, shares)
            elif w == 1:
                prev[cusip] = (issuer, value, shares)
            hist[w][cusip] = shares
        filed_q = [(cik, x) in best for x in QS]

        def hrow(cusip):                                   # [shares at QS[0], QS[1], ...]; None = no 13F that quarter
            return [round(hist[k].get(cusip, 0)) if filed_q[k] else None for k in range(len(QS))]
        acc, filed, _ = best[(cik, q)]
        name, state = meta[acc][0], meta[acc][1]
        total = sum(v for _, v, _ in cur.values())
        if not cur or total <= 0:
            continue
        has_prev = (cik, pq) in best
        rows, buys, sells = [], [], []
        n_new = n_add = n_trim = n_held = 0
        for cusip, (issuer, value, shares) in sorted(cur.items(), key=lambda kv: -kv[1][1]):
            p0 = prev.get(cusip)
            px = value / shares if shares else 0
            if not has_prev:
                st, chg = "", None
            elif not p0 or not p0[2]:
                st, chg = "N", None; n_new += 1
            else:
                d = (shares - p0[2]) / p0[2]
                st = "A" if d > 0.01 else "T" if d < -0.01 else "H"
                chg = round(d * 100, 1)
                n_add += st == "A"; n_trim += st == "T"; n_held += st == "H"
            if has_prev:
                dv = (shares - (p0[2] if p0 else 0)) * px            # dollars bought (+) or sold (-) at this quarter's price
                if st in ("N", "A"):
                    buys.append((dv, cusip))
                elif st == "T":
                    sells.append((-dv, cusip))
            rows.append([tick.get(cusip, ""), issuer, round(value), round(shares), round(value / total * 100, 2), st, chg, hrow(cusip)])
        sold = []
        if has_prev:
            for cusip, (issuer, value, shares) in prev.items():
                if cusip not in cur and value > 0:
                    sold.append([tick.get(cusip, ""), issuer, round(value), round(shares), hrow(cusip)])
                    sells.append((value, cusip))
            sold.sort(key=lambda r: -r[2])
        pos_by = {r[0] or r[1]: r for r in rows}
        name_n = nice(name)
        rec = {"cik": cik, "n": name_n, "st": state, "q": q, "pq": pq if has_prev else None, "qs": QS, "filed": filed, "v": round(total), "np": len(rows),
               "c": {"new": n_new, "add": n_add, "trim": n_trim, "held": n_held, "sold": len(sold)},
               "pos": rows[:MAX_POS], "sold": sold[:MAX_SOLD],
               "buys": [[tick.get(c, ""), cur[c][0], round(v)] for v, c in sorted(buys, reverse=True)[:20]],
               "sells": [[tick.get(c, ""), (cur.get(c) or prev.get(c))[0], round(v), "S" if c not in cur else "T"] for v, c in sorted(sells, reverse=True)[:20]]}
        (OUT / "m" / f"{cik}.json").write_text(json.dumps(rec, separators=(",", ":")), encoding="utf-8")
        top = next((r[0] for r in rows if r[0]), "")
        index.append([cik, name_n, round(total), len(rows), state, top])
        del pos_by
    con.close()
    WORK.unlink(missing_ok=True)
    index.sort(key=lambda r: -r[2])
    (OUT / "index.json").write_text(json.dumps({"q": q, "pq": pq, "m": index, "built": dt.date.today().isoformat()}, separators=(",", ":")), encoding="utf-8")
    STAMP.write_text(json.dumps({"zips": sig, "q": q, "n": len(index)}), encoding="utf-8")
    log(f"institutions: {len(index)} managers' {q} portfolios (vs {pq}) in {time.time() - t0:.0f}s")
    return len(index)


def _git(*a, check=True):
    return subprocess.run(["git", "-C", str(OUT), *a], capture_output=True, text=True, timeout=900, check=check)


def publish(cfg: dict | None = None) -> bool:
    """Commit and push the institution site (normal commits: only a new quarter's changes upload)."""
    repo = (cfg or {}).get("institutions_repo", REPO)
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        if not (OUT / ".git").exists():
            _git("init", "-q", "-b", "main")
            (OUT / ".nojekyll").write_text("", encoding="utf-8")
            (OUT / "index.html").write_text('<!doctype html><meta charset="utf-8"><title>Market Pulse 13F</title><p>Institutional 13F holdings for '
                                            '<a href="https://teapoop0001.github.io/market-pulse/">Market Pulse</a>, from the SEC Form 13F data sets. '
                                            'List: <a href="index.json">index.json</a></p>\n', encoding="utf-8")
        _git("add", "-A")
        owner = repo.split("/")[0]
        if _git("status", "--porcelain").stdout.strip():
            _git("-c", f"user.name={owner}", "-c", f"user.email={owner}@users.noreply.github.com", "commit", "-q", "-m",
                 f"13F holdings {dt.datetime.now():%Y-%m-%d %H:%M}")
        r = _git("push", "-q", f"https://github.com/{repo}.git", "main", check=False)
        if r.returncode != 0:
            log(f"institutions: push to {repo} failed: {r.stderr.strip()[-200:]}")
            return False
        log(f"institutions: published to https://{owner}.github.io/{repo.split('/')[1]}/")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"institutions: publish failed: {e}")
        return False


def run(cfg: dict | None = None, force: bool = False) -> None:
    """Rebuild when a new SEC quarterly file was indexed, then publish (also retries a push that failed before)."""
    try:
        built = build(force=force)
    except Exception as e:  # noqa: BLE001
        log(f"institutions: build failed: {e}"); return
    if built or ((OUT / "index.json").exists() and (OUT / ".git").exists() and _git("status", "--porcelain", check=False).stdout.strip()):
        publish(cfg)


if __name__ == "__main__":
    print(build(force=True))
