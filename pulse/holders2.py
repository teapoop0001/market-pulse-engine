"""Deep shareholder data for the Invest search ("who owns it" -> tap a holder -> their history).

Sources (found with precise digging, 2026-11-28; all public, no login, honest client name):
  - Nasdaq (api.nasdaq.com/api/company/<T>/institutional-holdings): every 13F holder of a stock with its latest share
    change, plus totals for increased / decreased / held / new / sold-out positions. Stocks only (ETFs are rejected).
  - 13f.info (/data/cusip/<CUSIP>/<year>/<quarter>): every 13F filer's position in a security for one quarter, from the
    SEC 13F filings; lining up the last 5 quarters shows when each holder first bought, added or trimmed. Covers ETFs too.
  - Nasdaq insider trades (/insider-trades): Form 4 buys and sells with date, insider, role, shares, price, shares held.
  - Ticker -> CUSIP comes from the 13F filings already cached for the bank-money tracker (data/13f, ~10,500 tickers).
  - The SEC's own quarterly 13F data sets (pulse/sec13f.py) are used first for every quarter they cover; 13f.info fills
    in the newest quarter until the SEC publishes its next file. (sec.gov needs a contact e-mail; the user approved it.)

Holdings change quarterly, so each ticker is refreshed weekly and only ~25 new tickers are fetched per run (ETFs and
tracked companies first). Past quarters never change and are cached for good. Output: app/data/h/<0-39>.json shards,
loaded by the app only when someone opens a holder list."""
import datetime as dt
import json
import re
import time

from . import DATA, ROOT
from .util import http_get, log

UA = "MarketPulse/2.0 (personal research)"
F13 = "https://13f.info"
NQ = "https://api.nasdaq.com/api/company"
CACHE = DATA / "holders2"
QDIR = DATA / "13f_cusip"
OUT = ROOT / "app" / "data" / "h"
SHARDS = 40
KEEP_ROWS = 400                     # per quarter file: the largest positions (enough to follow the top holders)


def shard_of(key: str) -> int:      # same hash as the app's shardOf()
    h = 0
    for i, ch in enumerate(key):
        h = (h + (i + 1) * ord(ch)) % 100003
    return h % SHARDS


def cusip_map() -> dict:
    """ticker -> CUSIP from every cached 13F filing (big managers hold nearly every US stock and ETF)."""
    f = DATA / "cusip_map.json"
    files = sorted((DATA / "13f").glob("*.json"))
    if f.exists():
        c = json.loads(f.read_text(encoding="utf-8"))
        if c.get("n_files") == len(files):
            return c["map"]
    m = {}
    for p in files:
        try:
            for r in json.loads(p.read_text(encoding="utf-8")):
                if r[0] and r[3] and not r[7]:
                    m.setdefault(r[0].upper(), r[3])
        except (ValueError, IndexError):
            continue
    f.write_text(json.dumps({"n_files": len(files), "map": m}), encoding="utf-8")
    return m


def quarters(n: int = 5, today: dt.date | None = None) -> list[tuple[int, int]]:
    """The last n 13F quarters that have been filed (filings are due 45 days after the quarter ends), newest first."""
    today = today or dt.date.today()
    y, q = today.year, (today.month - 1) // 3 + 1
    out = []
    while len(out) < n:
        q -= 1
        if q == 0:
            y, q = y - 1, 4
        end = dt.date(y, q * 3, 30 if q in (2, 3) else 31)
        if today >= end + dt.timedelta(days=46):
            out.append((y, q))
    return out


def _q13(cusip: str, y: int, q: int, latest: bool) -> list:
    """[[name, cik, report date, value $, shares], ...] largest first, for one CUSIP and quarter (cached)."""
    try:                                             # the SEC's own quarterly 13F data sets first (complete, no web call)
        from . import sec13f
        rows = sec13f.quarter(cusip, f"{y}Q{q}")
        if rows:
            return rows
    except Exception as e:  # noqa: BLE001
        log(f"holders2: SEC 13F lookup failed: {e}")
    QDIR.mkdir(parents=True, exist_ok=True)
    f = QDIR / f"{cusip}_{y}Q{q}.json"
    if f.exists() and (not latest or time.time() - f.stat().st_mtime < 7 * 86400):
        return json.loads(f.read_text(encoding="utf-8"))
    raw = json.loads(http_get(f"{F13}/data/cusip/{cusip}/{y}/{q}?options=exclude", timeout=60, ua=UA))["data"]
    agg = {}
    for r in raw:                                    # [[name, cik, cusip], [date, filing], value $000, shares, put/call]
        if r[4] or not r[3]:
            continue
        e = agg.setdefault(r[0][1], [r[0][0], r[0][1], r[1][0], 0.0, 0.0])
        e[3] += (r[2] or 0) * 1000
        e[4] += r[3] or 0
    rows = sorted(agg.values(), key=lambda e: -e[4])[:KEEP_ROWS]
    f.write_text(json.dumps(rows), encoding="utf-8")
    time.sleep(0.6)
    return rows


def _num(s):
    if s is None:
        return None
    s = str(s).replace("$", "").replace(",", "").replace("%", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _nasdaq(t: str, path: str) -> dict:
    # Nasdaq's edge rejects Python's TLS fingerprint (HTTP 403) but accepts curl's, with the same honest client name
    import subprocess
    for i in range(3):
        try:
            out = subprocess.run(["curl", "-s", "--max-time", "30", "-A", UA, "-H", "Accept: application/json, text/plain, */*",
                                  f"{NQ}/{t}/{path}"], capture_output=True, timeout=40, check=True,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout   # no console flash
            d = json.loads(out)
            break
        except Exception:  # noqa: BLE001
            if i == 2:
                raise
            time.sleep(3 * (i + 1))
    time.sleep(0.4)
    return d.get("data") or {}


def nasdaq_summary(t: str) -> dict | None:
    d = _nasdaq(t, "institutional-holdings?limit=1&type=TOTAL&sortColumn=marketValue&sortOrder=DESC")
    if not d:
        return None
    rows = {r["positions"]: (_num(r["holders"]), _num(r["shares"])) for r in
            ((d.get("activePositions") or {}).get("rows") or []) + ((d.get("newSoldOutPositions") or {}).get("rows") or [])}
    own = d.get("ownershipSummary") or {}
    return {"inst_pct": _num((own.get("SharesOutstandingPCT") or {}).get("value")),
            "increased": rows.get("Increased Positions"), "decreased": rows.get("Decreased Positions"),
            "held": rows.get("Held Positions"), "new": rows.get("New Positions"), "sold_out": rows.get("Sold Out Positions"),
            "holders": _num((d.get("holdingsTransactions") or {}).get("totalRecords"))}


def nasdaq_insiders(t: str, limit: int = 25) -> dict | None:
    d = _nasdaq(t, f"insider-trades?limit={limit}&type=ALL&sortColumn=lastDate&sortOrder=DESC")
    if not d:
        return None
    counts = {r["insiderTrade"]: (r.get("months3"), r.get("months12")) for r in ((d.get("numberOfTrades") or {}).get("rows") or [])}
    trades = []
    for r in (((d.get("transactionTable") or {}).get("table") or {}).get("rows") or [])[:limit]:
        trades.append([r.get("lastDate"), (r.get("insider") or "").title(), r.get("relation"), r.get("transactionType"),
                       _num(r.get("sharesTraded")), _num(r.get("lastPrice")), _num(r.get("sharesHeld")), r.get("ownType")])
    return {"buys_3m": _num((counts.get("Number of Open Market Buys") or (None,))[0]),
            "buys_12m": _num((counts.get("Number of Open Market Buys") or (None, None))[1]),
            "sells_3m": _num((counts.get("Number of Sells") or (None,))[0]),
            "sells_12m": _num((counts.get("Number of Sells") or (None, None))[1]), "trades": trades}


def deep(t: str, cusip: str, etf: bool = False) -> dict:
    """One ticker's full holder picture (see module docstring)."""
    qs = quarters(5)
    labels = [f"Q{q} {y}" for y, q in qs]
    hist = []
    for i, (y, q) in enumerate(qs):
        try:
            hist.append({r[1]: r for r in _q13(cusip, y, q, latest=(i == 0))})
        except Exception as e:  # noqa: BLE001
            log(f"holders2: {t} {y}Q{q} failed: {e}")
            hist.append({})
    if len(hist) > 2 and len(hist[1]) >= 20 and len(hist[0]) < len(hist[1]) / 4:
        # the newest quarter barely has anyone: the security changed CUSIP (reverse split, merger) or the data isn't in yet;
        # start from the quarter before instead of showing everyone as gone
        hist, labels = hist[1:], labels[1:]
    latest = sorted(hist[0].values(), key=lambda r: -r[4]) if hist and hist[0] else []
    holders = []
    for r in latest[:30]:
        cik = r[1]
        shares = [round(h[cik][4]) if cik in h else 0 for h in hist]
        held = [s > 0 for s in shares]
        k = 0
        while k + 1 < len(held) and held[k + 1]:
            k += 1
        since = labels[k] if k < len(labels) - 1 else "before " + labels[-1]
        holders.append({"name": r[0], "cik": cik, "date": r[2], "value": round(r[3]), "shares": shares,
                        "since": since, "chg": shares[0] - shares[1] if len(shares) > 1 else None})
    # biggest moves in the latest quarter among the largest positions
    prev = hist[1] if len(hist) > 1 else {}
    moves = []
    for cik, r in hist[0].items() if hist else []:
        before = prev.get(cik, [None] * 5)[4] or 0
        moves.append((r[0], round(r[4] - before), round(r[4]), before == 0))
    adds = sorted((m for m in moves if m[1] > 0), key=lambda m: -m[1])[:8]
    # sellers: only holders that filed in both quarters (a filer missing from the newest quarter is usually a late filer,
    # not a seller - e.g. Norges Bank files after most others)
    trims = sorted((m for m in moves if m[1] < 0), key=lambda m: m[1])[:8]
    rec = {"t": t, "cusip": cusip, "etf": etf, "quarters": labels, "holders": holders,
           "buyers": [list(m) for m in adds], "sellers": [list(m) for m in trims],
           "filers": len(hist[0]) if hist else 0, "fetched": dt.date.today().isoformat()}
    if not etf:
        try:
            rec["summary"] = nasdaq_summary(t)
        except Exception as e:  # noqa: BLE001
            log(f"holders2: {t} nasdaq holders failed: {e}")
        try:
            rec["insiders"] = nasdaq_insiders(t)
        except Exception as e:  # noqa: BLE001
            log(f"holders2: {t} insiders failed: {e}")
    return rec


def build_all(priority: list[tuple], max_new: int = 25, max_age_days: int = 7, cfg: dict | None = None, budget_s: int = 360) -> int:
    """priority = [(ticker, is_etf), ...] most important first. Refreshes up to max_new tickers this run, then writes
    every cached record into the app's data/h shards. Returns how many tickers have deep data."""
    now = time.time()
    CACHE.mkdir(parents=True, exist_ok=True)
    if cfg:                                          # new SEC quarterly file? (checked at most once a day)
        from . import sec13f
        stamp = sec13f.HOME / "checked.txt"
        if not stamp.exists() or now - stamp.stat().st_mtime > 86400:
            try:
                sec13f.update(cfg)
                stamp.write_text(dt.datetime.now().isoformat(), encoding="utf-8")
                from . import managers                   # every institution's portfolio, rebuilt when a new quarter arrives
                managers.run(cfg)
            except Exception as e:  # noqa: BLE001
                log(f"holders2: SEC 13F update failed: {e}")
    cmap = cusip_map()
    done, now = 0, time.time()
    t_end = now + budget_s                           # never hold up a Market Pulse update: the rest waits for the next run
    for item in priority:                            # (ticker, is_etf) or (ticker, is_etf, refresh age in days)
        t, etf = item[0], item[1]
        age = item[2] if len(item) > 2 else max_age_days
        if done >= max_new or time.time() > t_end:
            break
        c = cmap.get(t.upper())
        f = CACHE / f"{t}.json"
        if not c or (f.exists() and now - f.stat().st_mtime < age * 86400):
            continue
        try:
            f.write_text(json.dumps(deep(t, c, etf)), encoding="utf-8")
            done += 1
        except Exception as e:  # noqa: BLE001
            log(f"holders2: {t} failed: {e}")
    shards = [dict() for _ in range(SHARDS)]
    n = 0
    wanted = {x[0] for x in priority}
    for f in CACHE.glob("*.json"):
        if f.stem not in wanted:
            continue
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        shards[shard_of("h:" + f.stem)]["h:" + f.stem] = rec
        n += 1
    OUT.mkdir(parents=True, exist_ok=True)
    for i, sh in enumerate(shards):
        (OUT / f"{i}.json").write_text(json.dumps(sh, separators=(",", ":")), encoding="utf-8")
    log(f"holders2: refreshed {done}, {n} tickers with deep holder data")
    return n


def deep_tickers() -> set:
    return {f.stem for f in CACHE.glob("*.json")} if CACHE.exists() else set()
