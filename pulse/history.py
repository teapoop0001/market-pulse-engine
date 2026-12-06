"""Five years of real price history for every stock, ETF and coin in the app.

Weekly closes are cached in data/history.db (its own SQLite file, so a long backfill never blocks the news archive):
  stocks / ETFs  Yahoo chart API (adjusted close: dividends and splits included); Nasdaq's daily history as a fallback
                 (split-adjusted only), thinned to weekly.
  coins          Yahoo "<TICKER>-USD", else Kraken's weekly OHLC; either one is used only when its latest price is within
                 15% of the app's CoinGecko price, so a coin never borrows another coin's chart that shares its ticker.
export() turns the cache into app/data/p/<0-39>.json (key "p:" + the app's s:/c: key), the shards the Portfolio tab and the
search card read: yearly return over 1/3/5 years, volatility, worst drop, beta to the S&P 500 and 61 month-end closes.

Modes:  python market_pulse.py history backfill   - fetch everything missing (paced; ~2-3 hours the first time)
        python market_pulse.py history refresh N  - refresh the N stalest (collect runs do 30 each)
        python market_pulse.py history export
"""
from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
import time
import urllib.parse

from . import DATA, ROOT, DBDIR
from .util import http_get, log

APP_DATA = ROOT / "app" / "data"
SHARDS = 40
DB_PATH = DBDIR / "history.db"                 # outside the Google Drive folder on the PC (pulse/__init__.py)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
STALE_DAYS = 7
BENCH = "s:SPY"


def shard_of(key: str) -> int:      # same hash as the app's shardOf()
    h = 0
    for i, ch in enumerate(key):
        h = (h + (i + 1) * ord(ch)) % 100003
    return h % SHARDS


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=60)
    con.execute("CREATE TABLE IF NOT EXISTS hist (key TEXT PRIMARY KEY, fetched REAL, source TEXT, weeks TEXT, note TEXT)")
    return con


# ------------------------------------------------------------------ sources
class RateLimited(Exception):
    pass


def _get_json(url: str, timeout: int = 25):
    try:
        return json.loads(http_get(url, timeout=timeout, tries=1, ua=UA))
    except Exception as e:  # noqa: BLE001
        if "429" in str(e):
            raise RateLimited() from e
        if "404" in str(e):
            return None
        raise


def yahoo_weekly(sym: str) -> list[list] | None:
    """[[unix, adjusted close], ...] for up to 5 years of weeks, or None."""
    j = _get_json("https://query2.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym) + "?range=5y&interval=1wk&events=div%2Csplit")
    res = ((j or {}).get("chart") or {}).get("result") or []
    if not res:
        return None
    r = res[0]
    ts = r.get("timestamp") or []
    ind = r.get("indicators") or {}
    adj = ((ind.get("adjclose") or [{}])[0] or {}).get("adjclose") or ((ind.get("quote") or [{}])[0] or {}).get("close") or []
    out = [[t, round(c, 6)] for t, c in zip(ts, adj) if c is not None and c > 0]
    return out or None


def nasdaq_weekly(sym: str) -> list[list] | None:
    """Fallback for US listings: Nasdaq daily closes (split-adjusted, not dividend-adjusted) thinned to one per week."""
    if not sym.replace("-", "").isalpha():
        return None
    today = dt.date.today()
    rows = None
    for cls in ("stocks", "etf"):
        u = (f"https://api.nasdaq.com/api/quote/{urllib.parse.quote(sym.replace('-', '.'))}/historical?assetclass={cls}"
             f"&fromdate={today.replace(year=today.year - 5)}&todate={today}&limit=9999")
        j = _get_json(u)
        rows = ((((j or {}).get("data") or {}).get("tradesTable") or {}).get("rows")) or None
        if rows:
            break
    if not rows:
        return None
    weeks: dict = {}
    for row in rows:
        try:
            d = dt.datetime.strptime(row["date"], "%m/%d/%Y")
            c = float(row["close"].replace("$", "").replace(",", ""))
        except (KeyError, ValueError):
            continue
        wk = d.isocalendar()[:2]
        if wk not in weeks or d > weeks[wk][0]:
            weeks[wk] = (d, c)
    out = sorted([[int(d.replace(tzinfo=dt.timezone.utc).timestamp()), c] for d, c in weeks.values()])
    return out or None


_KRAKEN: dict | None = None


def kraken_weekly(ticker: str) -> list[list] | None:
    global _KRAKEN
    if _KRAKEN is None:
        _KRAKEN = {}
        try:
            j = _get_json("https://api.kraken.com/0/public/AssetPairs")
            for name, p in ((j or {}).get("result") or {}).items():
                ws = p.get("wsname") or ""
                if ws.endswith("/USD"):
                    _KRAKEN[ws[:-4].replace("XBT", "BTC").replace("XDG", "DOGE")] = name
        except Exception as e:  # noqa: BLE001
            log(f"history: kraken pairs failed: {e}")
    pair = _KRAKEN.get(ticker.upper())
    if not pair:
        return None
    j = _get_json(f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=10080")
    rows = next(iter(((j or {}).get("result") or {}).values()), None)
    if not isinstance(rows, list):
        return None
    cut = time.time() - 5.1 * 365.25 * 86400
    out = [[int(r[0]), float(r[4])] for r in rows if int(r[0]) >= cut and float(r[4]) > 0]
    return out or None


def _price_ok(weeks: list[list] | None, want: float | None) -> bool:
    if not weeks:
        return False
    if not want:
        return True
    return 0.85 <= weeks[-1][1] / want <= 1.15


# ------------------------------------------------------------------ universe + fetching
def universe() -> list[tuple[str, str, float | None]]:
    """[(key, ticker, current price)] for everything in the app's search index; the S&P 500 benchmark first."""
    idx = json.loads((APP_DATA / "search-index.json").read_text(encoding="utf-8"))
    prices: dict = {}
    for f in (APP_DATA / "s").glob("*.json"):
        try:
            for k, v in json.loads(f.read_text(encoding="utf-8")).items():
                prices[k] = v.get("price")
        except (OSError, ValueError):
            pass
    out = [(BENCH, "SPY", prices.get(BENCH))]
    out += [("s:" + r[0], r[0], prices.get("s:" + r[0])) for r in idx.get("stocks", []) if "s:" + r[0] != BENCH]
    out += [("c:" + r[0], r[1], prices.get("c:" + r[0])) for r in idx.get("coins", [])]
    return out


def fetch_one(key: str, ticker: str, price: float | None, yahoo_ok: bool) -> tuple[list | None, str]:
    if key.startswith("c:"):
        w = yahoo_weekly(ticker.upper() + "-USD") if yahoo_ok else None
        if _price_ok(w, price):
            return w, "yahoo"
        w = kraken_weekly(ticker)
        if _price_ok(w, price):
            return w, "kraken"
        return None, "none"
    w = yahoo_weekly(ticker) if yahoo_ok else None
    if w:
        return w, "yahoo"
    w = nasdaq_weekly(ticker)
    return (w, "nasdaq") if w else (None, "none")


def run(limit: int | None = None, pause: float = 0.6, only_missing: bool = False) -> int:
    """Fetch the stalest (or only the missing) assets. Backs off when Yahoo rate-limits and uses the fallbacks meanwhile."""
    con = connect()
    have = {k: f for k, f in con.execute("SELECT key, fetched FROM hist")}
    now = time.time()
    todo = [u for u in universe() if u[0] not in have or (not only_missing and now - have[u[0]] > STALE_DAYS * 86400)]
    todo.sort(key=lambda u: (u[0] != BENCH, have.get(u[0], 0)))
    if limit is not None:
        todo = todo[:limit]
    done = hits = 0
    yahoo_until = 0.0
    for key, tk, price in todo:
        try:
            w, src = fetch_one(key, tk, price, yahoo_ok=time.time() >= yahoo_until)
        except RateLimited:
            yahoo_until = time.time() + 120
            log("history: Yahoo rate limit; using the fallbacks for 2 minutes")
            try:
                w, src = fetch_one(key, tk, price, yahoo_ok=False)
            except Exception:  # noqa: BLE001
                w, src = None, "error"
        except Exception as e:  # noqa: BLE001
            w, src = None, "error"
            log(f"history: {key} failed: {e}")
        if src != "error":                          # errors are retried next time; "none" waits a week
            con.execute("INSERT OR REPLACE INTO hist VALUES (?,?,?,?,?)",
                        (key, time.time(), src, json.dumps(w) if w else None, None))
        done += 1
        hits += bool(w)
        if done % 100 == 0:
            con.commit()
            log(f"history: {done}/{len(todo)} fetched, {hits} with data")
        time.sleep(pause)
    con.commit()
    con.close()
    if todo:
        log(f"history: {done} fetched, {hits} with data")
    return done


# ------------------------------------------------------------------ stats + export
def _sig(v: float) -> float:
    return float(f"{v:.4g}")


def stats(weeks: list[list], bench: dict | None) -> dict | None:
    if not weeks or len(weeks) < 8:
        return None
    t_end, last = weeks[-1]

    def ann(years: float):
        cut = t_end - years * 365.25 * 86400
        if weeks[0][0] > cut + 21 * 86400:                     # not enough history for this window
            return None
        start = next(c for t, c in weeks if t >= cut)
        return _sig(((last / start) ** (1 / years) - 1) * 100)

    span = (t_end - weeks[0][0]) / (365.25 * 86400)
    lr = [math.log(b[1] / a[1]) for a, b in zip(weeks, weeks[1:]) if a[1] > 0 and b[1] > 0]
    mean = sum(lr) / len(lr)
    vol = math.sqrt(sum((x - mean) ** 2 for x in lr) / max(1, len(lr) - 1)) * math.sqrt(52)
    peak, mdd = weeks[0][1], 0.0
    for _, c in weeks:
        peak = max(peak, c)
        mdd = min(mdd, c / peak - 1)
    months: dict = {}
    for t, c in weeks:
        d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
        months[(d.year, d.month)] = c
    mk = sorted(months)[-61:]
    out = {"s": f"{mk[0][0]}-{mk[0][1]:02d}", "e": f"{mk[-1][0]}-{mk[-1][1]:02d}", "yrs": round(span, 1),
           "r1": ann(1), "r3": ann(3), "r5": ann(5), "all": _sig(((last / weeks[0][1]) ** (1 / max(span, 0.5)) - 1) * 100) if span >= 0.5 else None,
           "vol": _sig(vol * 100), "mdd": _sig(mdd * 100), "m": [_sig(months[k]) for k in mk]}
    if bench:                                                  # beta to the S&P 500 from overlapping weekly returns
        pairs = []
        for a, b in zip(weeks, weeks[1:]):
            wa, wb = bench.get(a[0] // 604800), bench.get(b[0] // 604800)
            if wa and wb and a[1] > 0:
                pairs.append((math.log(b[1] / a[1]), math.log(wb / wa)))
        if len(pairs) >= 26:
            mx = sum(p[0] for p in pairs) / len(pairs)
            my = sum(p[1] for p in pairs) / len(pairs)
            cov = sum((p[0] - mx) * (p[1] - my) for p in pairs)
            var = sum((p[1] - my) ** 2 for p in pairs)
            if var > 0:
                out["beta"] = round(cov / var, 2)
    return out


def export() -> int:
    con = connect()
    rows = con.execute("SELECT key, weeks FROM hist WHERE weeks IS NOT NULL").fetchall()
    con.close()
    bench = None
    for k, w in rows:
        if k == BENCH:
            bench = {t // 604800: c for t, c in json.loads(w)}
    shards = [dict() for _ in range(SHARDS)]
    n = 0
    for k, w in rows:
        try:
            st = stats(json.loads(w), bench)
        except Exception as e:  # noqa: BLE001
            log(f"history: stats {k}: {e}")
            continue
        if st:
            shards[shard_of("p:" + k)]["p:" + k] = st
            n += 1
    out = APP_DATA / "p"
    out.mkdir(parents=True, exist_ok=True)
    for i, sh in enumerate(shards):                            # overwrite in place (Drive can hold folder handles)
        (out / f"{i}.json").write_text(json.dumps(sh, separators=(",", ":")), encoding="utf-8")
    log(f"history: exported {n} assets to app/data/p")
    return n


def main(argv: list[str]) -> int:
    sub = argv[0] if argv else "refresh"
    if sub == "backfill":
        run(only_missing=True)
        export()
    elif sub == "refresh":
        run(limit=int(argv[1]) if len(argv) > 1 else 30)
        export()
    elif sub == "export":
        export()
    else:
        print(__doc__)
        return 2
    return 0
