"""OTC stocks for the Invest search, plus every company's former names so old names still find it
(search "Mullen" -> BINI, Bollinger Innovations, which left Nasdaq for OTC Pink in 2025).

Sources (tested 2026-11-30; public):
  - SEC company_tickers_exchange.json (www.sec.gov/files; contact e-mail UA, approved by the user for sec.gov only):
    every SEC-registered company's ticker with its market - Nasdaq, NYSE, CBOE, TXSE or OTC (~2,500 OTC tickers).
    Only companies that file with the SEC, so the shell names with no filings at all aren't added. Cached weekly.
  - Yahoo spark (query1.finance.yahoo.com/v7/finance/spark, 20 symbols a call, no crumb): price, 52-week range,
    12 monthly closes (1-year change) and which OTC tier it trades on (OTCQX, OTCQB, Pink, Expert/Grey).
    Refreshed every 6 hours.
  - SEC submissions (data.sec.gov/submissions/CIK##########.json): former company names with their dates, and the
    SEC industry (SIC) description. ~8,400 companies; 400 a run until all are done, then each every 30 days.
Output: OTC records go into the search shards like any stock (flag "otc"); former names go into search-index.json
as the 7th column of each stock row, so the app matches them."""
import datetime as dt
import json
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import DATA
from .util import http_get, log

CACHE = DATA / "otc"
EXCH = CACHE / "_sec_tickers_exchange.json"
QUOTES = CACHE / "quotes.json"
NAMES = CACHE / "sec_names.json"
_MEM: dict = {}
_LOCK = threading.Lock()

TIERS = {"OQX": "OTCQX", "OQB": "OTCQB", "PNK": "OTC Pink", "OEM": "Expert Market", "OGM": "Grey Market", "OBB": "OTC Bulletin Board"}


def _ua(cfg):
    from .sec13f import _ua as ua
    return ua(cfg)


def exchange_list(cfg: dict) -> list:
    """[[cik, name, ticker, exchange], ...] from the SEC (weekly)."""
    if "x" in _MEM:
        return _MEM["x"]
    rows = None
    try:
        if time.time() - EXCH.stat().st_mtime < 7 * 86400:
            rows = json.loads(EXCH.read_text(encoding="utf-8"))["data"]
    except (OSError, ValueError, KeyError):
        pass
    if rows is None:
        try:
            from .leaders import _sec
            raw = _sec("https://www.sec.gov/files/company_tickers_exchange.json", _ua(cfg))
            CACHE.mkdir(parents=True, exist_ok=True)
            EXCH.write_bytes(raw)
            rows = json.loads(raw)["data"]
        except Exception as e:  # noqa: BLE001
            log(f"otc: SEC ticker list failed: {e}")
            try:
                rows = json.loads(EXCH.read_text(encoding="utf-8"))["data"]
            except (OSError, ValueError, KeyError):
                rows = []
    _MEM["x"] = rows
    return rows


def _nice(name: str) -> str:
    """'BOLLINGER INNOVATIONS, INC.' -> 'Bollinger Innovations, Inc.' (SEC names are often all caps)."""
    if not name or name != name.upper():
        return name
    small = {"of", "and", "the", "for", "de", "a", "an", "in", "on"}
    out = []
    for i, w in enumerate(name.lower().split()):
        if w in small and i:
            out.append(w)
        elif len(w) <= 3 and w.strip(".,").isalpha() and w.strip(".,") in {"usa", "us", "ii", "iii", "iv", "plc", "ltd", "llc", "nv", "sa", "ag", "se", "lp", "reit"}:
            out.append(w.upper() if w.strip(".,") not in {"ltd"} else w.capitalize())
        else:
            out.append(w[:1].upper() + w[1:])
    return " ".join(out).replace("Llc", "LLC").replace("Ltd.", "Ltd.")


def otc_tickers(cfg: dict, listed: set) -> list[tuple[str, str, int]]:
    out, seen = [], set()
    for cik, name, t, ex in exchange_list(cfg):
        if ex != "OTC" or not t or t in listed or t in seen:
            continue
        seen.add(t)
        out.append((t.upper(), _nice(name), cik))
    return out


def refresh_quotes(tickers: list[str], max_age_h: float = 6, budget_s: int = 150) -> dict:
    try:
        q = json.loads(QUOTES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        q = {"ts": 0, "q": {}}
    if time.time() - q.get("ts", 0) < max_age_h * 3600 and q.get("q"):
        return q["q"]
    out = dict(q.get("q") or {})
    t_end = time.time() + budget_s
    batches = [tickers[i:i + 20] for i in range(0, len(tickers), 20)]

    def one(b):
        if time.time() > t_end:
            return
        u = "https://query1.finance.yahoo.com/v7/finance/spark?symbols=" + urllib.parse.quote(",".join(x.replace(".", "-") for x in b)) + "&range=1y&interval=1mo"
        try:
            res = (json.loads(http_get(u, timeout=30, tries=2)).get("spark") or {}).get("result") or []
        except Exception as e:  # noqa: BLE001
            log(f"otc: quote batch failed: {e}")
            return
        for r in res:
            try:
                resp = (r.get("response") or [{}])[0]
                m = resp.get("meta") or {}
                closes = [c for c in (((resp.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if c]
                px = m.get("regularMarketPrice")
                if px is None:
                    continue
                last = m.get("regularMarketTime")
                rec = {"price": px, "hi52": m.get("fiftyTwoWeekHigh") or (max(closes) if closes else None),
                       "lo52": m.get("fiftyTwoWeekLow") or (min(closes) if closes else None),
                       "chg52": round((px / closes[0] - 1) * 100, 1) if closes and closes[0] else None,
                       "tier": TIERS.get(m.get("exchangeName"), m.get("fullExchangeName") or "OTC"), "cur": m.get("currency"),
                       "as_of": dt.datetime.fromtimestamp(last, dt.timezone.utc).strftime("%Y-%m-%d") if last else None}
                with _LOCK:
                    out[r["symbol"].replace("-", ".") if r["symbol"].replace("-", ".") in tickers else r["symbol"]] = rec
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.3)

    with ThreadPoolExecutor(3) as ex:
        list(ex.map(one, batches))
    CACHE.mkdir(parents=True, exist_ok=True)
    QUOTES.write_text(json.dumps({"ts": time.time(), "q": out}), encoding="utf-8")
    log(f"otc: prices for {len(out)} of {len(tickers)} OTC stocks")
    return out


# ------------------------------------------------------------ former names + SEC industry
def _names() -> dict:
    if "n" not in _MEM:
        try:
            _MEM["n"] = json.loads(NAMES.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _MEM["n"] = {}
    return _MEM["n"]


def refresh_names(cfg: dict, ciks: list[int], per_run: int = 400, max_age_days: int = 30, budget_s: int = 120) -> int:
    from .leaders import _sec
    n = _names()
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    todo = sorted({c for c in ciks if str(c) not in n or n[str(c)].get("f", "") < cutoff}, key=lambda c: (str(c) in n, (n.get(str(c)) or {}).get("f", "")))[:per_run]
    if not todo:
        return len(n)
    ua, t_end, done = _ua(cfg), time.time() + budget_s, 0
    today = dt.date.today().isoformat()
    for c in todo:
        if time.time() > t_end:
            break
        try:
            j = json.loads(_sec("https://data.sec.gov/submissions/CIK%010d.json" % int(c), ua))
        except Exception as e:  # noqa: BLE001
            if "404" in str(e):
                n[str(c)] = {"f": today}
            continue
        n[str(c)] = {"f": today, "former": [[x.get("name"), (x.get("to") or "")[:10]] for x in (j.get("formerNames") or []) if x.get("name")][:8],
                     "sic": j.get("sicDescription") or None}
        done += 1
    CACHE.mkdir(parents=True, exist_ok=True)
    try:                                                     # another run may have saved meanwhile: keep the newer of each
        for k, v in json.loads(NAMES.read_text(encoding="utf-8")).items():
            if k not in n or v.get("f", "") > n[k].get("f", ""):
                n[k] = v
    except (OSError, ValueError):
        pass
    tmp = NAMES.with_suffix(".tmp")
    tmp.write_text(json.dumps(n, separators=(",", ":")), encoding="utf-8")
    tmp.replace(NAMES)
    log(f"otc: former names checked for {done} companies, {len(n)} done")
    return len(n)


def cik_map(cfg: dict) -> dict:
    if "c" not in _MEM:
        _MEM["c"] = {t.upper(): cik for cik, _n, t, _x in exchange_list(cfg) if t}
    return _MEM["c"]


def former(cfg: dict, t: str) -> list:
    """[[former name, until YYYY-MM-DD], ...] newest first."""
    c = cik_map(cfg).get(t.upper().replace("-", "."))
    return [[_nice(f[0]), f[1]] for f in ((_names().get(str(c)) or {}).get("former") or [])] if c else []


def sic(cfg: dict, t: str) -> str | None:
    c = cik_map(cfg).get(t.upper().replace("-", "."))
    return (_names().get(str(c)) or {}).get("sic") if c else None


def run(cfg: dict, listed: list[str]) -> None:
    """One collect run: OTC prices (every 6 h) and a batch of former names."""
    ls = set(listed)
    otc = otc_tickers(cfg, ls)
    refresh_quotes([t for t, _n, _c in otc])
    cm = cik_map(cfg)
    ciks = [c for t, _n, c in otc] + [cm[t] for t in listed if t in cm]
    refresh_names(cfg, ciks, per_run=int(cfg.get("former_names_per_run", 400)))


def records(cfg: dict, listed: set) -> list[dict]:
    """Search-card records for OTC stocks that have a price."""
    try:
        q = json.loads(QUOTES.read_text(encoding="utf-8")).get("q") or {}
    except (OSError, ValueError):
        q = {}
    out = []
    for t, name, _cik in otc_tickers(cfg, listed):
        p = q.get(t)
        if not p:
            continue
        flags = ["OTC market: thin trading, lighter disclosure rules, higher risk"]
        if p["price"] is not None and p["price"] < 1:
            flags.append("Penny stock (under $1)")
        if p.get("tier") in ("Expert Market", "Grey Market"):
            flags.append(p["tier"] + ": quotes restricted, very hard to trade")
        out.append({"t": t, "name": name, "otc": 1, "light": 1, "sec": "otc", "secs": [], "price": p["price"], "chg52": p.get("chg52"),
                    "lo52": p.get("lo52"), "hi52": p.get("hi52"), "mcap": None, "exch": p.get("tier") or "OTC", "otc_tier": p.get("tier") or "OTC",
                    "cur": p.get("cur"), "as_of": p.get("as_of"), "industry": sic(cfg, t), "sector": None, "analysts": 0, "rating": None,
                    "flags": flags, "score": 0, "tier": "low", "verdict": {"label": "Not rated · OTC", "strong": False},
                    "fwd": None, "up": None, "revs": None, "ttm": None, "y0_eps": None, "y1_eps": None, "earnings": None, "deals_90d": 0, "holders": None})
    return out
