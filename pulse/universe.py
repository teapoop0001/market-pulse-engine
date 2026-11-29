"""Search universe for the app's Invest search: S&P 500, MidCap 400, SmallCap 600 and popular names; top coins.

  stocks  S&P 500 members from Wikipedia's constituents table (cached 7 days); their analyst data is refreshed once a day
          into the outlook table (the same data the tracked companies use), shareholders weekly via invest.holders_cached
  coins   CoinGecko's top 150 by market cap (stablecoins skipped), matched to Yahoo symbols once and cached, then priced
          with the same Yahoo history as the tracked coins (invest.build_crypto)
"""
import datetime as dt
import html
import json
import re

from . import DATA, db
from .util import http_get, log

STOCKS_FILE = DATA / "universe_stocks.json"
COINS_FILE = DATA / "universe_coins.json"
STABLE = re.compile(r"usd|eur|dai$|^gho$|^frax|^tusd|^pyusd|^usde|^usds|^fdusd|^rlusd|^bfusd|^usd1", re.I)


INDEX_PAGES = {"S&P 500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
               "S&P MidCap 400": "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
               "S&P SmallCap 600": "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"}
# widely followed US-listed names outside those indexes (big foreign ADRs, Nasdaq-100 extras, crypto miners and
# treasuries, recent IPOs); any symbol Yahoo doesn't know simply drops out
POPULAR = ("ASML ARM PDD MELI TEAM AZN SHOP SPOT BABA NIO TSM SAP SONY TM NVO BIDU JD LI TME BILI FUTU SE NU CPNG GRAB "
           "SOFI RIVN LCID HOOD MSTR CRCL RDDT CRWV NBIS SMCI MARA RIOT CLSK IREN CIFR HUT BITF WULF CORZ BTDR GLXY BMNR SBET "
           "AMC BB SNAP PINS ROKU DKNG AFRM UPST PATH AI SOUN BBAI ACHR JOBY SERV CELH DJT GEMI BLSH ETOR FIG KLAR CHYM "
           "SNOW MDB ZS OKTA TWLO DOCU ZM ABNB DASH U RBLX COIN PLTR APP NET CRWD DDOG HUBS TTD").split()


def _index_members(url: str) -> dict:
    page = http_get(url).decode("utf-8", "replace")
    for tbl in re.findall(r'<table[^>]*wikitable[^>]*>.*?</table>', page, re.S):
        out = {}
        for r in re.findall(r"<tr[^>]*>(.*?)</tr>", tbl, re.S)[1:]:
            cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)]
            if len(cells) >= 2 and cells[0] and re.fullmatch(r"[A-Z.\-]{1,6}", cells[0]):
                out[cells[0].replace(".", "-")] = cells[1]
        if len(out) > 100:
            return out
    return {}


def sp500(max_age_days: int = 7) -> dict:
    """{yahoo_symbol: name} for the search universe: S&P 500 + MidCap 400 + SmallCap 600 + POPULAR (BRK.B -> BRK-B)."""
    if STOCKS_FILE.exists():
        c = json.loads(STOCKS_FILE.read_text(encoding="utf-8"))
        if (dt.datetime.now() - dt.datetime.fromisoformat(c["fetched"])).days < max_age_days and c.get("v") == 2:
            return c["stocks"]
    out = {}
    for label, url in INDEX_PAGES.items():
        try:
            m = _index_members(url)
            out.update({k: v for k, v in m.items() if k not in out})
            log(f"universe: {len(m)} {label} companies")
        except Exception as e:  # noqa: BLE001
            log(f"universe: {label} list failed ({e})")
    extra = [t for t in POPULAR if t not in out]
    if extra:                                                 # names from Yahoo so they can be searched by name too
        import concurrent.futures as cf

        def name_of(sym):
            try:
                m = json.loads(http_get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d"))["chart"]["result"][0]["meta"]
                return sym, m.get("longName") or m.get("shortName")
            except Exception:  # noqa: BLE001
                return sym, None
        with cf.ThreadPoolExecutor(6) as ex:
            for sym, nm in ex.map(name_of, extra):
                if nm:
                    out[sym] = re.sub(r",? (Inc\.?|Corp\.?|Corporation|Ltd\.?|plc|N\.V\.|S\.A\.|Holdings?|Group|Limited)$", "", nm).strip()
    if len(out) < 400 and STOCKS_FILE.exists():
        return json.loads(STOCKS_FILE.read_text(encoding="utf-8"))["stocks"]
    STOCKS_FILE.write_text(json.dumps({"fetched": dt.datetime.now().isoformat(), "v": 2, "stocks": out}), encoding="utf-8")
    return out


def refresh_stock_outlook(con, tickers: list[str]) -> None:
    """Analyst data for the search universe, once a day per ticker: anything not yet fetched or tried today is fetched
    (so newly added tickers are picked up the same day); tickers Yahoo can't price are not retried until tomorrow."""
    today = dt.date.today().isoformat()
    st = db.get_state(con, "universe_outlook") or {}
    tried = set(st.get("tried", [])) if st.get("day") == today else set()
    have = {r["ticker"] for r in con.execute("SELECT ticker FROM outlook WHERE date=?", (today,))}
    todo = [t for t in tickers if t not in have and t not in tried]
    if not todo:
        return
    from .watchlist import _outlook
    _outlook(con, todo)
    db.set_state(con, "universe_outlook", {"day": today, "tried": sorted(tried | set(todo))})
    log(f"universe: analyst data fetched for {len(todo)} companies")


def top_coins(tracked: set, max_age_days: int = 7) -> dict:
    """{yahoo_symbol: name} for CoinGecko's top 150 coins not already tracked; symbols verified against Yahoo's name."""
    if COINS_FILE.exists():
        c = json.loads(COINS_FILE.read_text(encoding="utf-8"))
        if (dt.datetime.now() - dt.datetime.fromisoformat(c["fetched"])).days < max_age_days:
            return {s: n for s, n in c["coins"].items() if s not in tracked}
    try:
        cg = json.loads(http_get("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=150&page=1"))
    except Exception as e:  # noqa: BLE001
        log(f"universe: CoinGecko failed ({e})")
        return {}
    import concurrent.futures as cf

    def match(c):
        sym, name = c["symbol"].upper(), c["name"]
        if STABLE.search(c["symbol"]) or (c.get("current_price") and 0.97 < c["current_price"] < 1.03):
            return None                                  # stablecoins: no price story to screen
        try:
            d = json.loads(http_get("https://query2.finance.yahoo.com/v1/finance/search?q=" + sym + "-USD&quotesCount=8&newsCount=0"))
            for q in d.get("quotes", []):
                if q.get("quoteType") != "CRYPTOCURRENCY" or q["symbol"].split("-")[0].rstrip("0123456789") != sym:
                    continue
                yname = (q.get("shortName") or q.get("longname") or "").lower()
                if name.lower().split()[0] in yname:
                    return q["symbol"], name
        except Exception:  # noqa: BLE001
            pass
        return None

    with cf.ThreadPoolExecutor(4) as ex:
        found = dict(m for m in ex.map(match, cg) if m)
    COINS_FILE.write_text(json.dumps({"fetched": dt.datetime.now().isoformat(), "coins": found}), encoding="utf-8")
    log(f"universe: {len(found)} top coins matched to Yahoo symbols")
    return {s: n for s, n in found.items() if s not in tracked}


# ------------------------------------------------------------ every US-listed stock (search coverage)
ALL_FILE = DATA / "universe_all_us.json"
BULK_FILE = DATA / "bulk_quotes.json"
_SKIP_NAME = re.compile(r"\b(warrants?|units?|rights?|preferred|depositary shares? representing|notes due|debentures?|"
                        r"trust preferred|perpetual|% |subordinated|beneficial interest|when issued)\b", re.I)


def all_us_stocks(max_age_days: int = 7) -> dict:
    """{symbol: name} for every common stock / ADR on Nasdaq, NYSE, NYSE American and NYSE Arca (Nasdaq Trader symbol
    directory), without ETFs, test issues, warrants, units, rights and preferreds. Cached 7 days."""
    if ALL_FILE.exists():
        c = json.loads(ALL_FILE.read_text(encoding="utf-8"))
        if (dt.datetime.now() - dt.datetime.fromisoformat(c["fetched"])).days < max_age_days:
            return c["stocks"]
    out = {}
    try:
        for url, sym_i, name_i, etf_i, test_i in (("https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt", 0, 1, 6, 3),
                                                  ("https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt", 0, 1, 4, 6)):
            for line in http_get(url).decode("utf-8", "replace").splitlines()[1:]:
                f = line.split("|")
                if len(f) < 7 or f[0].startswith("File Creation"):
                    continue
                sym, name = f[sym_i].strip(), f[name_i].strip()
                if f[etf_i] == "Y" or f[test_i] == "Y" or not re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", sym) or _SKIP_NAME.search(name):
                    continue
                name = re.sub(r"\s*-\s*(Class [A-Z] )?(Common Stock|Ordinary Shares|American Depositary Shares).*$", "", name)
                name = re.sub(r"\s+(Common Stock|Ordinary Shares|Class [A-Z] Common Stock|American Depositary Shares).*$", "", name)
                name = re.sub(r",? (Inc\.?|Corp\.?|Corporation|Ltd\.?|plc|N\.V\.|S\.A\.|Limited)$", "", name.strip())
                out[sym.replace(".", "-")] = name.strip()
    except Exception as e:  # noqa: BLE001
        log(f"universe: US symbol directory failed ({e})")
        return json.loads(ALL_FILE.read_text(encoding="utf-8"))["stocks"] if ALL_FILE.exists() else {}
    ALL_FILE.write_text(json.dumps({"fetched": dt.datetime.now().isoformat(), "stocks": out}), encoding="utf-8")
    log(f"universe: {len(out)} US-listed stocks")
    return out


def nasdaq_screener() -> dict:
    """Every US stock in one request from Nasdaq's public screener: price, day change, market cap, sector, industry,
    country. {symbol: {...}} using Yahoo-style symbols (BRK/B -> BRK-B)."""
    import shutil
    import subprocess
    # Nasdaq refuses Python's own HTTP client (connection fingerprint) but serves curl, which ships with Windows 10+
    curl = shutil.which("curl") or r"C:\Windows\System32\curl.exe"
    r = subprocess.run([curl, "-s", "--max-time", "90", "-A", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/130.0 Safari/537.36", "-H", "Accept: application/json",
                        "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&offset=0&download=true"],
                       capture_output=True, timeout=120)
    if r.returncode:
        raise RuntimeError(f"curl exit {r.returncode}")
    rows = json.loads(r.stdout.decode("utf-8", "replace"))["data"]["rows"]
    num = lambda s: float(str(s).replace("$", "").replace(",", "").replace("%", "")) if s not in (None, "", "NA") else None
    out = {}
    for r in rows:
        try:
            out[r["symbol"].strip().replace("/", "-").replace("^", "-P")] = {
                "regularMarketPrice": num(r.get("lastsale")), "regularMarketChangePercent": num(r.get("pctchange")),
                "marketCap": num(r.get("marketCap")) or None, "regularMarketVolume": num(r.get("volume")) or None,
                "sector": r.get("sector") or None,
                "industry": r.get("industry") or None, "country": r.get("country") or None}
        except ValueError:
            continue
    return out


def bulk_quotes(symbols: list[str], max_age_min: int = 180) -> dict:
    """Light data for every stock, cached 3 hours. Two sources merged:
      Nasdaq screener (one request for all stocks): price, day change, market cap, sector, industry
      Yahoo batch quotes (about 150 per request, one quick try each, skipped while Yahoo is rate-limiting): analyst
      rating, EPS this year / next year, 1-year change, 52-week range, mean price target."""
    import time
    import urllib.parse
    cache = json.loads(BULK_FILE.read_text(encoding="utf-8")) if BULK_FILE.exists() else {"fetched": "2000-01-01T00:00:00", "q": {}}
    if (dt.datetime.now() - dt.datetime.fromisoformat(cache["fetched"])).total_seconds() < max_age_min * 60 and \
            len(set(symbols) - set(cache["q"])) < 50:
        return cache["q"]
    q = cache["q"]
    try:
        nd = nasdaq_screener()
        for s, d in nd.items():
            q.setdefault(s, {}).update({k: v for k, v in d.items() if v is not None})
        log(f"universe: Nasdaq screener prices for {len(nd)} stocks")
    except Exception as e:  # noqa: BLE001
        log(f"universe: Nasdaq screener failed ({e})")
    keep = ("longName", "shortName", "averageAnalystRating", "epsCurrentYear", "epsForward", "epsTrailingTwelveMonths",
            "fiftyTwoWeekChangePercent", "fiftyTwoWeekLow", "fiftyTwoWeekHigh", "fullExchangeName", "targetPriceMean",
            "regularMarketPrice", "marketCap", "averageDailyVolume3Month", "regularMarketVolume", "sharesOutstanding",
            "trailingPE", "forwardPE", "priceToBook", "dividendYield", "trailingAnnualDividendYield")
    got, misses = 0, 0
    try:
        from .sources import _yahoo_session
        op, crumb = _yahoo_session()
        for i in range(0, len(symbols), 150):
            chunk = symbols[i:i + 150]
            try:
                url = "https://query1.finance.yahoo.com/v7/finance/quote?symbols=" + ",".join(chunk) + "&crumb=" + urllib.parse.quote(crumb)
                for r in json.loads(op.open(url, timeout=30).read())["quoteResponse"]["result"]:
                    q.setdefault(r["symbol"], {}).update({k: r[k] for k in keep if r.get(k) is not None})
                    got += 1
            except Exception:  # noqa: BLE001  (rate-limited: give Yahoo a short rest, stop after 3 misses in a row)
                misses += 1
                if misses >= 3:
                    break
                time.sleep(5)
                continue
            misses = 0
            time.sleep(1)
    except Exception as e:  # noqa: BLE001
        log(f"universe: Yahoo batch quotes unavailable ({e})")
    log(f"universe: Yahoo batch quotes for {got} stocks")
    cache["fetched"] = dt.datetime.now().isoformat()
    BULK_FILE.write_text(json.dumps(cache), encoding="utf-8")
    return q


def refresh_rolling_outlook(con, tickers: list[str], per_run: int = 300, max_age_days: int = 7) -> None:
    """Full analyst data (revenue forecasts, targets, revisions) for stocks outside the indexes, a few hundred per run:
    oldest first, so every stock gets the full report within a few hours and is refreshed weekly after that."""
    latest = {r["ticker"]: r["d"] for r in con.execute("SELECT ticker, max(date) d FROM outlook GROUP BY ticker")}
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    st = db.get_state(con, "rolling_outlook_tried") or {}
    today = dt.date.today().isoformat()
    tried = set(st.get("tried", [])) if st.get("day") == today else set()
    todo = [t for t in tickers if (latest.get(t) or "") < cutoff and t not in tried]
    todo.sort(key=lambda t: latest.get(t) or "")
    todo = todo[:per_run]
    if not todo:
        return
    from .watchlist import _outlook
    _outlook(con, todo)
    db.set_state(con, "rolling_outlook_tried", {"day": today, "tried": sorted(tried | set(todo))})
    log(f"universe: rolling analyst data for {len(todo)} more stocks")
