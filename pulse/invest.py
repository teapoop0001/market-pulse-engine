"""Investment screen for the app's Invest tab: ranks every tracked company on forward-looking signals and lists the deals
still ahead. A screen of where the numbers point, for research - not advice, and never a buy/sell call.

Signals per company (latest analyst data in the outlook table, refreshed with each report):
  forward revenue growth   next fiscal year's consensus revenue vs this year's          30%
  analyst target upside    mean price target vs price (3+ analysts only)              25%
  estimate revisions       this year's EPS estimate now vs 90 days ago                 20%
  analyst consensus        strong buy 1.0 ... sell 0.0                                  15%
  deal momentum            deal / partnership headlines naming it in the last 90 days   10%
Each signal becomes a 0-1 rank among the companies that have it (missing = 0.5), then weighted to a 0-100 score.
"Good odds" here means many analysts agree and estimates are rising: the screen requires 3+ analysts and shows the
spread of targets (low-high) so the uncertainty is visible.
"""
import datetime as dt
import json
import re
import time

from . import DATA
from .deals import classify, deal_type
from .sources import companies
from .util import log

HOLDERS_FILE = DATA / "holders_cache.json"

WEIGHTS = {"fwd_growth": 0.30, "upside": 0.25, "revisions": 0.20, "consensus": 0.15, "deal_momentum": 0.10}
RATING = {"strong_buy": 1.0, "buy": 0.75, "outperform": 0.75, "hold": 0.4, "underperform": 0.15, "sell": 0.0, "strong_sell": 0.0}



def _r2(v):
    try:
        return None if v is None else round(float(v), 2)
    except (TypeError, ValueError):
        return None

def _rank(vals: dict) -> dict:
    xs = sorted(v for v in vals.values() if v is not None)
    if len(xs) < 2:
        return {k: 0.5 for k in vals}
    out = {}
    for k, v in vals.items():
        if v is None:
            out[k] = 0.5
        else:
            lo = sum(1 for x in xs if x < v)
            eq = sum(1 for x in xs if x == v)
            out[k] = (lo + (eq - 1) / 2) / (len(xs) - 1)
    return out


def stock_verdict(rating: str, score: float, analysts: int) -> dict:
    """Market Pulse rating for a stock: the analysts' consensus combined with our signal score. A screen, not advice."""
    r = (rating or "").lower().replace(" ", "_")
    if analysts >= 3 and r == "strong_buy" and score >= 70:
        label = "Strong Buy"
    elif analysts >= 3 and r in ("strong_buy", "buy") and score >= 55:
        label = "Buy"
    elif r in ("underperform", "sell", "strong_sell"):
        label = "Not a buy"
    elif analysts < 3:
        label = "Not rated"
    else:
        label = "Hold"
    return {"label": label, "strong": label == "Strong Buy"}


def crypto_verdict(score: float, mcap, flags: list) -> dict:
    """Crypto has no analysts: a strong signal needs a high momentum/news score, a $100M+ market cap and clean data."""
    if score >= 70 and (mcap or 0) >= 1e8 and "check price data" not in flags and "thin trading" not in flags:
        label = "Strong Buy signal"
    elif score >= 55:
        label = "Positive signal"
    else:
        label = "Not a strong buy"
    return {"label": label, "strong": label == "Strong Buy signal"}


def holders_cached(tickers: list[str], max_age_days: int = 7, max_new: int | None = None) -> dict:
    """Largest shareholders per ticker (Yahoo, via banks.holders), cached for a week: holdings change with quarterly
    13F filings, so refetching every 30 minutes would only add load."""
    from .banks import holders
    cache = json.loads(HOLDERS_FILE.read_text(encoding="utf-8")) if HOLDERS_FILE.exists() else {}
    now = dt.datetime.now()
    stale = [t for t in tickers if t not in cache or cache[t].get("data", {}).get("error") or cache[t].get("data", {}).get("v") != 2
             or (now - dt.datetime.fromisoformat(cache[t]["fetched"])).days >= max_age_days]
    if max_new is not None:
        stale = [t for t in stale if t not in cache][:max_new] + [t for t in stale if t in cache][:max_new // 2]
    if stale:
        for t, d in holders(stale).items():
            cache[t] = {"fetched": now.isoformat(timespec="minutes"), "data": d}
        HOLDERS_FILE.write_text(json.dumps(cache), encoding="utf-8")
        log(f"invest: shareholders refreshed for {len(stale)} companies")
    return {t: cache[t]["data"] for t in tickers if t in cache}


ETF_FILE = DATA / "etf_cache.json"
ETFS_DEFAULT = ["VOO", "SCHD", "SPY", "IVV", "VTI", "QQQ", "QQQM", "VUG", "VGT", "VYM", "VIG", "JEPI", "JEPQ", "SCHG", "DIA",
                "IWM", "SMH", "SOXX", "DRAM", "XLK", "XLE", "XLF", "ARKK", "VT", "VXUS", "BND", "GLD", "SLV", "IBIT", "SPLG", "DGRO"]


ISSUER_HOLDINGS = {"DRAM": "roundhill"}          # funds whose Yahoo holdings list is short: read the issuer's daily file


def roundhill_holdings(t: str) -> dict | None:
    """Roundhill's public daily holdings file (the one its fund page loads). Stocks and the swaps on the same company
    are added together (that is the fund's real exposure); T-bills, money funds, currencies and cash are left out.
    Returns {"top": [[ticker, name, weight 0-1], ...], "aum": net assets} or None."""
    import csv
    import io
    import urllib.request
    day = dt.date.today()
    for back in range(8):
        d = day - dt.timedelta(days=back)
        url = f"https://www.roundhillinvestments.com/assets/data/FilepointRoundhill.40RU.RU_Holdings_{d:%m%d%Y}.csv"
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30).read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        if not raw.startswith("Date,"):
            continue
        rows = [r for r in csv.reader(io.StringIO(raw)) if len(r) > 9 and r[1] == t]
        if not rows:
            continue
        nav = float(rows[0][9] or 0)
        groups: dict = {}
        for r in rows:
            tk, name = r[2].strip(), r[4].strip()
            if re.search(r"treasury|obligations|cash|\b(yuan|won|dollar|yen|euro|rupee|pound|franc)\b", name, re.I) or tk.startswith("Cash"):
                continue
            mv = float(r[7] or 0)
            base = re.sub(r"-SWAP.*$", "", name, flags=re.I)
            key = " ".join(re.sub(r"[^a-z ]", " ", base.lower()).split()[:2])
            g = groups.setdefault(key, {"name": None, "tk": None, "mv": 0.0})
            g["mv"] += mv
            if " TRS " not in tk:                     # a real share line: use its name and ticker (US ticker first)
                us = re.fullmatch(r"[A-Z]{1,5}", tk)
                if g["name"] is None or us:
                    g["name"] = name
                if us or g["tk"] is None:
                    g["tk"] = tk if us else (g["tk"] or tk)
            elif g["name"] is None:
                g["name"] = base.title().replace("Corporation", "Corp")
        top = sorted(groups.values(), key=lambda g: -g["mv"])
        return {"top": [[g["tk"], g["name"], round(g["mv"] / nav, 4)] for g in top if nav and g["mv"] > 0][:10], "aum": nav or None,
                "asof": f"{d:%Y-%m-%d}"}
    return None


def build_etfs(cfg: dict, max_age_h: int = 20) -> list[dict]:
    """Popular ETFs for the Invest search (config "invest_etfs" overrides): price, 1-year change, yield, expense ratio,
    assets, 3/5-year returns, top holdings with weights and sector mix, from Yahoo; cached for most of a day."""
    from .sources import _summary, _yahoo_session
    tickers = cfg.get("invest_etfs") or ETFS_DEFAULT
    cache = json.loads(ETF_FILE.read_text(encoding="utf-8")) if ETF_FILE.exists() else {}
    fresh = cache.get("at") and (dt.datetime.now() - dt.datetime.fromisoformat(cache["at"])).total_seconds() < max_age_h * 3600
    if not fresh or set(tickers) - set(cache.get("rows", {})):
        op, crumb = _yahoo_session()
        rows = cache.get("rows", {})
        g = lambda d, k: (d.get(k) or {}).get("raw") if isinstance(d.get(k), dict) else d.get(k)
        for t in tickers:
            try:
                r = _summary(op, crumb, t, "price,summaryDetail,defaultKeyStatistics,topHoldings,fundProfile")
            except Exception as e:  # noqa: BLE001
                log(f"invest: ETF {t} failed: {e}")
                continue
            pr, sd, ks, th, fp = (r.get(k) or {} for k in ("price", "summaryDetail", "defaultKeyStatistics", "topHoldings", "fundProfile"))
            fees = fp.get("feesExpensesInvestment") or {}
            rows[t] = {"name": pr.get("longName") or pr.get("shortName") or t, "price": g(pr, "regularMarketPrice"),
                       "chg": g(pr, "regularMarketChangePercent"), "lo52": g(sd, "fiftyTwoWeekLow"), "hi52": g(sd, "fiftyTwoWeekHigh"),
                       "chg52": g(ks, "52WeekChange"), "yield": g(sd, "yield"), "aum": g(sd, "totalAssets") or g(ks, "totalAssets"),
                       "er": g(fees, "annualReportExpenseRatio"), "ytd": g(ks, "ytdReturn"), "r3": g(ks, "threeYearAverageReturn"),
                       "r5": g(ks, "fiveYearAverageReturn"), "family": fp.get("family"), "category": fp.get("categoryName"),
                       "top": [[h.get("symbol"), h.get("holdingName"), g(h, "holdingPercent")] for h in th.get("holdings", [])[:10]],
                       "sectors": sorted(([k, v.get("raw")] for d in th.get("sectorWeightings", []) for k, v in d.items()
                                          if isinstance(v, dict) and v.get("raw")), key=lambda x: -x[1])[:8]}
            if ISSUER_HOLDINGS.get(t) == "roundhill":
                try:
                    ih = roundhill_holdings(t)
                    if ih:
                        rows[t]["top"] = ih["top"]
                        rows[t]["aum"] = ih["aum"] or rows[t]["aum"]
                except Exception as e:  # noqa: BLE001
                    log(f"invest: {t} issuer holdings failed: {e}")
            time.sleep(0.3)
        cache = {"at": dt.datetime.now().isoformat(timespec="minutes"), "rows": rows}
        ETF_FILE.write_text(json.dumps(cache), encoding="utf-8")
    pct = lambda v: None if v is None else round(v * 100, 2)
    out = []
    for t in tickers:
        e = cache["rows"].get(t)
        if not e:
            continue
        out.append({"t": t, "name": e["name"], "etf": 1, "sec": "etf", "secs": [], "light": False, "flags": [], "score": 0, "tier": "moderate",
                    "price": e["price"], "chg": e.get("chg") if e.get("chg") is None or abs(e["chg"]) > 1 else pct(e["chg"]),
                    "lo52": e["lo52"], "hi52": e["hi52"], "chg52": pct(e["chg52"]), "yield": pct(e["yield"]), "aum": e["aum"],
                    "er": pct(e["er"]), "ytd": pct(e["ytd"]), "r3": pct(e["r3"]), "r5": pct(e["r5"]), "family": e["family"],
                    "category": e["category"], "top": [[s, n, pct(w)] for s, n, w in e["top"]], "sectors": [[k, pct(v)] for k, v in e["sectors"]],
                    "verdict": {"label": "ETF", "strong": False}, "holders": None})
    return out


def build(con, cfg: dict, sections: list[dict]) -> dict:
    sec_of_theme = {t["id"]: t.get("section", "main") for t in cfg["themes"]}
    comps = companies(cfg)
    secs_of: dict = {}                                   # a company can be tracked in several sections
    for th in cfg["themes"]:
        sec = th.get("section", "main")
        if sec == "deals_wire":
            continue
        for g in th["groups"]:
            for sym in g["symbols"]:
                if sec not in secs_of.setdefault(sym, []):
                    secs_of[sym].append(sec)
    outlook = {r["ticker"]: (json.loads(r["data"]), r["date"]) for r in con.execute(
        "SELECT ticker, data, date FROM outlook o WHERE date = (SELECT max(date) FROM outlook WHERE ticker = o.ticker)")}

    # deal momentum + deals ahead, from every section's 90-day tracker (already in the feed)
    mentions: dict = {}
    ahead, seen = [], set()
    for s in sections:
        for d in s.get("deals", []):
            for t in d.get("tickers") or []:
                mentions[t] = mentions.get(t, 0) + 1
            key = d["title"].lower()
            if key in seen:
                continue
            seen.add(key)
            # "ahead" = not done yet: in talks / rumoured, or announced with a future step (pending, to acquire, plans, LOI)
            pending = d["kind"] == "talk" or any(w in key for w in ("to acquire", "to buy", "to merge", "pending", "plans to",
                                                                    "letter of intent", " loi", "agrees to", "agreed to",
                                                                    "proposed", "expected to close", "intends to", "will acquire"))
            if pending and d.get("type") in ("ma", "partner", "funding", "contract"):
                ahead.append({**d, "sec": s["id"]})
    ahead.sort(key=lambda d: d.get("date") or "", reverse=True)

    from .universe import refresh_stock_outlook, sp500
    entries = [(t, c["name"], sec_of_theme.get(c["theme"], "main"), secs_of.get(t) or [sec_of_theme.get(c["theme"], "main")])
               for t, c in comps.items()]
    # tracked companies listed abroad (Paris, Brussels, Sydney, Toronto...): searchable too, priced in their own currency
    foreign = {}
    for th in cfg["themes"]:
        if th.get("section") == "deals_wire":
            continue
        for g in th["groups"]:
            for sym, name in g["symbols"].items():
                if "." in sym and not (sym.startswith("^") or "=" in sym or "ETF" in name or sym.endswith("-USD")):
                    foreign.setdefault(sym, (name, th.get("section", "main")))
    missing = sorted(t for t in comps if t not in outlook)           # e.g. US over-the-counter shares (GLNCY): not in the screener
    if foreign or missing:
        refresh_stock_outlook(con, sorted(foreign) + missing)
        outlook = {r["ticker"]: (json.loads(r["data"]), r["date"]) for r in con.execute(
            "SELECT ticker, data, date FROM outlook o WHERE date = (SELECT max(date) FROM outlook WHERE ticker = o.ticker)")}
    entries += [(t, n, s, secs_of.get(t) or [s]) for t, (n, s) in foreign.items()]
    extra = {t: n for t, n in sp500().items() if t not in comps}
    if extra:
        refresh_stock_outlook(con, sorted(extra))
        outlook = {r["ticker"]: (json.loads(r["data"]), r["date"]) for r in con.execute(
            "SELECT ticker, data, date FROM outlook o WHERE date = (SELECT max(date) FROM outlook WHERE ticker = o.ticker)")}
    entries += [(t, n, "sp500", []) for t, n in extra.items()]
    from .universe import all_us_stocks, bulk_quotes, refresh_rolling_outlook
    rest = {t: n for t, n in all_us_stocks().items() if t not in comps and t not in extra}
    if rest:
        refresh_rolling_outlook(con, sorted(rest))
        outlook = {r["ticker"]: (json.loads(r["data"]), r["date"]) for r in con.execute(
            "SELECT ticker, data, date FROM outlook o WHERE date = (SELECT max(date) FROM outlook WHERE ticker = o.ticker)")}
    entries += [(t, n, "us", []) for t, n in rest.items()]
    bulk = bulk_quotes(sorted({e[0] for e in entries}))

    raw = {}
    for t, cname, csec, csecs in entries:
        o, date = outlook.get(t, ({}, None))
        if not o or o.get("error"):
            o = {}
        b = bulk.get(t) or {}
        if not o and not b.get("regularMarketPrice"):
            continue                                   # no data at all yet (rolling refresh will get it)
        light = not o                                  # only the bulk quote so far
        rating = o.get("rating")
        if not rating and b.get("averageAnalystRating"):
            try:
                mean = float(str(b["averageAnalystRating"]).split()[0])
                rating = ("strong_buy" if mean <= 1.5 else "buy" if mean <= 2.5 else "hold" if mean <= 3.5
                          else "underperform" if mean <= 4.5 else "sell")
            except ValueError:
                rating = None
        y0r, y1r = o.get("y0_rev"), o.get("y1_rev")
        fwd = (y1r / y0r - 1) if (y0r and y1r and y0r > 0) else None
        if fwd is None and (b.get("epsCurrentYear") or 0) > 0 and b.get("epsForward"):
            fwd = b["epsForward"] / b["epsCurrentYear"] - 1          # light data: EPS growth stands in for revenue growth
        price = b.get("regularMarketPrice") or o.get("price")        # current price first (bulk quote, <= 3 h old)
        if o.get("currency") and o.get("currency") not in ("USD", None) and o.get("price"):
            price = o.get("price")                     # a foreign home listing: keep its own currency (targets are in it)
        tgt = o.get("target_mean") or b.get("targetPriceMean")
        n = o.get("analysts") or (3 if (light and rating) else 0)
        upside = (tgt / price - 1) if (tgt and price and n >= 3) else None
        if upside is not None and upside > 3:
            upside = None                       # a 4x+ target is usually stale or mismatched data
        e0, e90 = o.get("y0_eps", b.get("epsCurrentYear")), o.get("y0_eps_90d_ago")
        rev = max(-1.0, min(1.0, (e0 - e90) / abs(e90))) if (e0 is not None and e90) else None
        flags = []
        if e0 is not None and e0 < 0:
            flags.append("loss-making")
        if light:
            flags.append("basic data")
        elif n < 3:
            flags.append("thin coverage")
        if fwd is not None and fwd > 1.5:
            flags.append("growth from a small base")
        if price is not None and price < 1:
            flags.append("under $1")
        raw[t] = {"t": t, "name": cname, "sec": csec, "secs": csecs, "price": price, "light": light, "cur": o.get("currency"),
                  "mcap": b.get("marketCap"), "chg52": b.get("fiftyTwoWeekChangePercent"), "lo52": b.get("fiftyTwoWeekLow"),
                  "hi52": b.get("fiftyTwoWeekHigh"), "exch": b.get("fullExchangeName"),
                  "sector": b.get("sector"), "industry": b.get("industry"),
                  "fwd_growth": fwd, "upside": upside, "revisions": rev, "consensus": RATING.get((o.get("rating") or "").lower()),
                  "deal_momentum": mentions.get(t, 0) or None, "deals_90d": mentions.get(t, 0), "analysts": n,
                  "rating": (rating or "").replace("_", " "), "t_low": o.get("target_low"), "t_mean": tgt,
                  "t_high": o.get("target_high"), "y0_rev": y0r, "y1_rev": y1r, "y1_end": o.get("y1_end"),
                  "earnings": o.get("earnings_date"), "as_of": date, "flags": flags,
                  "y0_eps": o.get("y0_eps", b.get("epsCurrentYear")), "y1_eps": o.get("y1_eps", b.get("epsForward")), "y0_end": o.get("y0_end"),
                  "ttm": o.get("revenue_growth_ttm"),
                  # liquidity and value (Yahoo batch quote): average daily shares traded, shares out, P/E, P/B, yield
                  "avgvol": b.get("averageDailyVolume3Month") or b.get("regularMarketVolume"), "shares": b.get("sharesOutstanding"),
                  "pe": _r2(b.get("trailingPE")), "fpe": _r2(b.get("forwardPE")), "pb": _r2(b.get("priceToBook")),
                  "dy": _r2(b.get("dividendYield") if b.get("dividendYield") is not None
                            else (b["trailingAnnualDividendYield"] * 100 if b.get("trailingAnnualDividendYield") else None))}
    ranks = {k: _rank({t: r[k] for t, r in raw.items()}) for k in WEIGHTS}
    for t, r in raw.items():
        r["score"] = round(100 * sum(w * ranks[k][t] for k, w in WEIGHTS.items()), 1)
        r["sb"] = [round(100 * ranks[k][t]) for k in WEIGHTS]          # each signal's rank among all stocks (0-100), for the app's "how it's rated"
        r["tier"] = "strong" if r["score"] >= 70 else "moderate" if r["score"] >= 55 else "weak"

    def pct(v):
        return None if v is None else round(v * 100, 1)

    covered_all = [r for r in raw.values() if r["analysts"] >= 3 and not r["light"]]
    own = holders_cached(sorted(raw), max_new=300)
    etfs = build_etfs(cfg)
    # deep holder data (13F history, insider trades): ETFs and tracked companies first, then the largest stocks
    from . import holders2
    pri = [(e["t"], True) for e in etfs]
    from . import coinholders
    pri += [(t, True) for t in coinholders.etf_tickers()]       # spot crypto ETFs: their holders are a coin's institutions
    pri += [(r["t"], False) for r in sorted((r for r in raw.values() if r["secs"]), key=lambda r: -(r["mcap"] or 0))]
    pri += [(r["t"], False) for r in sorted(raw.values(), key=lambda r: -(r["mcap"] or 0))[:600]]
    pri += [(r["t"], False, 14) for r in sorted(raw.values(), key=lambda r: -(r["mcap"] or 0))]   # then every other stock, refreshed every 2 weeks
    seen_p = set()
    pri = [x for x in pri if not (x[0] in seen_p or seen_p.add(x[0]))]
    try:
        holders2.build_all(pri, max_new=int(cfg.get("deep_holders_per_run", 100)), cfg=cfg)
    except Exception as e:  # noqa: BLE001
        log(f"invest: deep holders failed: {e}")
    try:                                         # who holds each coin: treasury companies + institutions via spot ETFs
        coinholders.run(budget_s=int(cfg.get("coinholders_budget_s", 60)))
    except Exception as e:  # noqa: BLE001
        log(f"invest: coin holders failed: {e}")
    # politician trades: new House/Senate disclosures since the last run (pulse/congress.py)
    try:
        from . import congress
        congress.run(int(cfg.get("congress_max_pages", 400)))
    except Exception as e:  # noqa: BLE001
        log(f"invest: congress trades failed: {e}")
    # leadership: the CEO's background and how their earlier companies did (pulse/leaders.py), biggest first
    try:
        from . import leaders
        lp = [(r["t"], r["name"]) for r in sorted((r for r in raw.values() if r["secs"]), key=lambda r: -(r["mcap"] or 0))]
        lp += [(r["t"], r["name"]) for r in sorted(raw.values(), key=lambda r: -(r["mcap"] or 0))[:800]]
        seen_l = set()
        leaders.build_all([x for x in lp if not (x[0] in seen_l or seen_l.add(x[0]))], cfg, max_new=int(cfg.get("leaders_per_run", 12)))
    except Exception as e:  # noqa: BLE001
        log(f"invest: leaders failed: {e}")
    deep_set = holders2.deep_tickers()
    for e in etfs:
        if e["t"] in deep_set:
            e["deep"] = 1

    def slim(r):
        o = own.get(r["t"]) or {}
        hold = None if o.get("error") or not o else {
            "inst": pct(o.get("inst_pct")), "insider": pct(o.get("insider_pct")), "n": o.get("n_inst"),
            "top": [[h, pct(p), d] for h, p, d in (o.get("top") or [])[:5] if p is not None],
            "top10": [[h[0], pct(h[1]), h[2], h[3], h[4], pct(h[5])] for h in (o.get("top10") or []) if h[1] is not None],
            "funds": [[h[0], pct(h[1]), h[2], h[3], h[4], pct(h[5])] for h in (o.get("funds") or []) if h[1] is not None]}
        if hold is not None and r["t"] in deep_set:
            hold["deep"] = 1
        return {**{k: r[k] for k in ("t", "name", "sec", "secs", "price", "light", "mcap", "chg52", "lo52", "hi52", "exch", "sector", "industry", "analysts", "rating", "t_low", "t_mean", "t_high", "y0_rev",
                                     "y1_rev", "y0_end", "y1_end", "y0_eps", "y1_eps", "earnings", "as_of", "flags", "score",
                                     "tier", "deals_90d", "cur", "avgvol", "shares", "pe", "fpe", "pb", "dy")},
                "fwd": pct(r["fwd_growth"]), "up": pct(r["upside"]), "revs": pct(r["revisions"]), "ttm": pct(r["ttm"]),
                "steady": not r["flags"] and r["analysts"] >= 10, "holders": hold, **({"deep": 1} if r["t"] in deep_set else {}),
                "sb": r.get("sb"), "verdict": stock_verdict(r["rating"], r["score"], r["analysts"])}

    everything = sorted(raw.values(), key=lambda r: r["score"], reverse=True)    # search: every US stock
    # dividends for every search card: one cheap quote pass for all, payment histories for payers (biggest first, weekly)
    try:
        from . import dividends
        dividends.run([e["t"] for e in etfs] + [r["t"] for r in sorted(raw.values(), key=lambda r: -(r["mcap"] or 0))],
                      max_hist=int(cfg.get("dividend_histories_per_run", 400)))
    except Exception as e:  # noqa: BLE001
        log(f"invest: dividends failed: {e}")
    # stock split history for every search card (pulse/splits.py): ETFs + stocks, biggest first, a few hundred a run
    try:
        from . import splits
        splits.run([e["t"] for e in etfs] + [r["t"] for r in sorted(raw.values(), key=lambda r: -(r["mcap"] or 0))],
                   per_run=int(cfg.get("splits_per_run", 400)))
    except Exception as e:  # noqa: BLE001
        log(f"invest: splits failed: {e}")
    # OTC stocks for search + every company's former names (pulse/otc.py)
    try:
        from . import otc
        otc.run(cfg, [e["t"] for e in etfs] + list(raw.keys()))
    except Exception as e:  # noqa: BLE001
        log(f"invest: OTC / former names failed: {e}")
    # About each asset: what it does, use case, specialty, what sets it apart (pulse/profiles.py)
    try:
        from . import profiles
        profiles.run(cfg)
    except Exception as e:  # noqa: BLE001
        log(f"invest: about failed: {e}")
    covered = [r for r in covered_all if r["secs"]]                               # rankings: tracked sections only
    ideas = sorted(covered, key=lambda r: r["score"], reverse=True)
    growth = sorted((r for r in covered if r["fwd_growth"] is not None), key=lambda r: r["fwd_growth"], reverse=True)
    steady = [r for r in ideas if not r["flags"] and r["analysts"] >= 10]     # profitable, widely covered
    rising = sorted((r for r in covered if r["revisions"] is not None and r["revisions"] > 0), key=lambda r: r["revisions"], reverse=True)
    return {"generated": dt.datetime.now().isoformat(timespec="minutes"), "n_screened": len(raw), "n_covered": len(covered),
            "all": [slim(r) for r in ideas], "search_stocks": etfs + [slim(r) for r in everything if r["t"] not in {e["t"] for e in etfs}], "growth": [r["t"] for r in growth[:60]],
            "rising": [r["t"] for r in rising[:60]], "ahead": ahead[:80],
            "weights": {"Forward revenue growth": 30, "Analyst target upside": 25, "Estimate revisions (90 days)": 20,
                        "Analyst consensus": 15, "Deal momentum (90 days)": 10}}


# ------------------------------------------------------------ crypto (no analysts or 13F holders: price action + news)
# One CoinGecko pull covers ~1,000 coins (top 1,000 by market cap + the whole gaming category) with 24h / 7d / 30d /
# 200d / 1y changes, market cap, volume and distance from the all-time high, so any reasonably sized altcoin is searchable.
CRYPTO_FILE = DATA / "crypto_cache.json"
CG_MARKETS = ("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page={page}"
              "&price_change_percentage=24h,7d,30d,200d,1y{extra}")
CRYPTO_WEIGHTS = {"r30": 0.30, "r7": 0.15, "r200": 0.15, "news": 0.20, "turnover": 0.20}
CRYPTO_CONTEXT = r"crypto|token|coin|blockchain|defi|web3|airdrop|listing|exchange|stablecoin|memecoin|altcoin|nft|onchain|on-chain|layer|chain|staking|wallet|binance|coinbase|base|solana|ethereum|bitcoin|dex|etf"


def _cg_pages(extra: str = "", pages=(1, 2, 3, 4)) -> list[dict]:
    from .util import http_get
    out = []
    for p in pages:
        for attempt in range(3):
            try:
                out += json.loads(http_get(CG_MARKETS.format(page=p, extra=extra)))
                break
            except Exception as e:  # noqa: BLE001  (CoinGecko's free API rate-limits bursts: wait and retry)
                if attempt == 2:
                    log(f"crypto: CoinGecko page {p}{extra} failed: {e}")
                time.sleep(20)
        time.sleep(2.5)
    return out


def build_crypto(con, cfg: dict, max_age_min: int = 120) -> list[dict]:
    """Every coin in CoinGecko's top 1,000 plus its gaming category, ranked on 30 / 7 / 200-day momentum, news mentions
    in the last 30 days (only headlines with crypto context count) and turnover (24h volume / market cap, i.e. how
    actively it trades). Coins Market Pulse tracks (majors + gaming tokens) are marked "tracked". Cached two hours."""
    import re

    if CRYPTO_FILE.exists():
        cached = json.loads(CRYPTO_FILE.read_text(encoding="utf-8"))
        if (dt.datetime.now() - dt.datetime.fromisoformat(cached["fetched"])).total_seconds() < max_age_min * 60:
            return cached["coins"]
    top = _cg_pages(pages=range(1, 11))                    # top 2,500 by market cap
    gaming = _cg_pages("&category=gaming", pages=(1,))
    if not top:
        return json.loads(CRYPTO_FILE.read_text(encoding="utf-8"))["coins"] if CRYPTO_FILE.exists() else []

    # what Market Pulse already tracks, by ticker (Yahoo symbols like AXS-USD / IMX10603-USD -> AXS / IMX)
    tracked_tk, gaming_tk = set(), set()
    for s in (cfg.get("crypto_watch") or {}):
        tracked_tk.add(s.split("-")[0].rstrip("0123456789").upper())
    for th in cfg["themes"]:
        if th["id"] == "crypto_gaming":
            for g in th["groups"]:
                for s in g["symbols"]:
                    if s.endswith("-USD"):
                        tk = s.split("-")[0].rstrip("0123456789").upper()
                        tracked_tk.add(tk)
                        if tk not in ("BTC", "ETH", "SOL", "POL"):
                            gaming_tk.add(tk)
    gaming_ids = {c["id"] for c in gaming}

    seen, coins = set(), []
    for c in top + gaming:
        if c["id"] in seen or not c.get("current_price"):
            continue
        seen.add(c["id"])
        sym = (c.get("symbol") or "").upper()
        if re.search(r"USD|EUR", sym) and 0.97 < (c.get("current_price") or 0) < 1.03:
            continue                                         # stablecoins: nothing to screen
        mcap, vol = c.get("market_cap") or None, c.get("total_volume") or None
        pct = lambda k: None if c.get(k) is None else c[k] / 100
        coins.append({"t": c["id"], "tk": sym, "name": c["name"], "rank": c.get("market_cap_rank"),
                      "gaming": c["id"] in gaming_ids or sym in gaming_tk, "tracked": sym in tracked_tk and (c.get("market_cap_rank") or 9999) < 3000,
                      "price": c["current_price"], "r1": pct("price_change_percentage_24h_in_currency"),
                      "r7": pct("price_change_percentage_7d_in_currency"), "r30": pct("price_change_percentage_30d_in_currency"),
                      "r200": pct("price_change_percentage_200d_in_currency"), "r365": pct("price_change_percentage_1y_in_currency"),
                      "from_ath": pct("ath_change_percentage"), "ath_date": (c.get("ath_date") or "")[:10],
                      "mcap": mcap, "vol24": vol, "turnover": (vol / mcap) if (vol and mcap) else None})

    # news: last 30 days of headlines; a coin counts only when the headline also has crypto context
    since = (dt.datetime.utcnow() - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ctx = re.compile(r"\b(" + CRYPTO_CONTEXT + r")\b", re.I)
    titles = [r["title"] for r in con.execute("SELECT title FROM articles WHERE published >= ?", (since,)) if ctx.search(r["title"] or "")]
    for r in coins:
        parts = [r"(?i:" + re.escape(r["name"]) + r")"] if len(r["name"]) >= 4 else []
        if len(r["tk"]) >= 3:
            parts.append(r"\$?" + re.escape(r["tk"]))         # ticker only in capitals
        if not parts:
            r["news"] = None
            continue
        pat = re.compile(r"\b(" + "|".join(parts) + r")\b")
        r["news"] = sum(1 for t in titles if pat.search(t)) or None
    ranks = {k: _rank({r["t"]: r[k] for r in coins}) for k in CRYPTO_WEIGHTS}
    for r in coins:
        r["news30"] = r.pop("news") or 0
        r["score"] = round(100 * sum(w * ranks[k][r["t"]] for k, w in CRYPTO_WEIGHTS.items()), 1)
        r["sb"] = [round(100 * ranks[k][r["t"]]) for k in CRYPTO_WEIGHTS]
        r["tier"] = "strong" if r["score"] >= 70 else "moderate" if r["score"] >= 55 else "weak"
        flags = []
        if (r["mcap"] or 0) < 50e6:
            flags.append("micro cap")
        if (r["vol24"] or 0) < 1e6:
            flags.append("thin trading")
        if r["from_ath"] is not None and r["from_ath"] < -0.9:
            flags.append("down 90%+ from its high")
        if r["r1"] is not None and abs(r["r1"]) > 0.5:
            flags.append("check price data")
        r["flags"] = flags
        for k in ("r1", "r7", "r30", "r200", "r365", "from_ath", "turnover"):
            r[k] = None if r[k] is None else round(r[k] * 100, 1)
        r["verdict"] = crypto_verdict(r["score"], r["mcap"], flags + (["thin trading"] if "thin trading" in flags else []))
    coins.sort(key=lambda r: r["score"], reverse=True)
    CRYPTO_FILE.write_text(json.dumps({"fetched": dt.datetime.now().isoformat(), "coins": coins}), encoding="utf-8")
    log(f"invest: crypto screen {len(coins)} coins ({sum(r['tracked'] for r in coins)} tracked)")
    return coins
