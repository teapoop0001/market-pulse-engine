"""Data feed for the Market Pulse app (app/ folder): one JSON file with everything the app shows.

Written after every collect run (every 30 minutes) and after every report, to app/data/feed.json:
  live      top stories right now (balanced across sections) + the newest 150 stories of the last 24 hours
  sections  for each report section: latest brief per period (Markdown), live quotes, top stories of the last 3 days,
            and the 90-day partnerships / mergers / contracts / funding tracker
The app is a static page, so any web host can serve the app folder; publishing it is a separate step.
"""
import datetime as dt
import json
from pathlib import Path
import re
import time

from . import REPORTS, ROOT, db, docs
from .analysis import rank_stories
from .sources import Matcher, fetch_live_quotes
from .util import iso, log, utcnow

APP_DATA = ROOT / "app" / "data"
SUBTITLES = {
    "global": "The market-moving news across US and global markets: indices, central banks, inflation, jobs, trade, bonds, oil and big earnings",
    "main": "Commodities first, metals & mining, AI, self-driving and autonomy",
    "cyber": "Breaches and hacks, threat actors, zero-days, government security testing",
    "quantum": "Quantum computing advances, post-quantum security, quantum & energy",
    "magnets": "Permanent-magnet supply chain, rare earths, growth watchlist",
    "frontier": "AI-driven frontier tech with 2027-2030 milestones",
    "crypto_market": "The top 500 coins: markets, regulation, hacks, exchanges, stablecoins and deals",
    "crypto_gaming": "Gaming companies x crypto projects",
    "take_two": "Take-Two Interactive and GTA VI",
    "banks": "Bank failures, runs, rescues, breaches and enforcement ($5B+ banks and money managers)",
}


def _section_of(cfg: dict) -> dict:
    return {t["id"]: t.get("section", "main") for t in cfg["themes"]}


def _story(s: dict, sec_of: dict) -> dict:
    pub = s.get("published")
    summ = (s.get("summary") or "") if s.get("origin") == "niche" else ""
    return {"t": s["title"], "u": s.get("link") or s.get("url") or "", "s": s.get("source", ""),
            "sec": sec_of.get(s.get("theme"), "main"), "p": iso(pub) if pub else None, "n": s.get("coverage", 1),
            "niche": s.get("origin") == "niche", "rumor": bool(s.get("rumor")), "tk": (s.get("tickers") or [])[:4],
            "sum": summ[:240]}


def _latest_briefs(section: str) -> dict:
    """Newest saved brief (reports/<date>-<slug>-<period>.md) for each of the section's periods."""
    out = {}
    slug = "" if section == "main" else section.replace("_", "-") + "-"
    for period in docs.SECTIONS[section]["periods"]:
        files = sorted(REPORTS.glob(f"????-??-??-{slug}{period}.md"), reverse=True)
        if not files:
            continue
        md = files[0].read_text(encoding="utf-8", errors="replace")
        md = re.sub(r"\A#[^\n]*Market Pulse[^\n]*\n+", "", md)   # drop the file's own title line; the app shows its own
        out[period] = {"title": docs.SECTIONS[section]["label"] + (" " if section != "main" else "") + period.title(),
                       "date": files[0].name[:10], "md": md}
    return out


SHARDS = 40


class _Skip(Exception):
    pass


def shard_of(key: str) -> int:
    """Same small hash as the app (app.js shardOf): sum of character codes times position, mod SHARDS."""
    h = 0
    for i, ch in enumerate(key):
        h = (h + (i + 1) * ord(ch)) % 100003
    return h % SHARDS


def write_search(con, generated: str, stocks: list[dict], coins: list[dict], extra: list[dict] | None = None) -> None:
    """Search for the phone in two steps: data/search-index.json (symbol, name, rating, score: small, loaded when the
    search box is used) and data/s/<0-39>.json (full report cards, loaded only for the result someone opens)."""
    plans: dict = {}
    for p in con.execute("SELECT ticker, plan, target, status, source_url FROM plans WHERE status NOT IN ('achieved','cancelled') "
                         "ORDER BY updated DESC"):
        if len(plans.setdefault(p["ticker"], [])) < 6:
            plans[p["ticker"]].append({"plan": p["plan"], "target": p["target"], "status": p["status"], "url": p["source_url"]})
    shards = [dict() for _ in range(SHARDS)]
    idx_s, idx_c = [], []
    try:
        from . import dividends
    except Exception:  # noqa: BLE001
        dividends = None
    try:
        from . import splits
    except Exception:  # noqa: BLE001
        splits = None
    try:                                               # OTC stocks + former company names (pulse/otc.py)
        from . import otc
        _cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        listed = {r["t"] for r in stocks}
        stocks = list(stocks) + otc.records(_cfg, listed)
    except Exception as e:  # noqa: BLE001
        log(f"app feed: OTC stocks skipped: {e}")
        otc = None
    for r in stocks:
        key = "s:" + r["t"]
        if r["t"] in plans:
            r["plans"] = plans[r["t"]]
        if dividends:                                  # dividend details for the card (pulse/dividends.py)
            try:
                dv = dividends.card(r["t"])
            except Exception:  # noqa: BLE001
                dv = None
            if dv:
                r["div"] = dv
                if r.get("dy") is None and dv.get("yield") is not None:
                    r["dy"] = dv["yield"]
                if r.get("etf") and r.get("yield") is None and dv.get("yield") is not None:
                    r["yield"] = dv["yield"]
        if splits:                                     # stock split history (pulse/splits.py)
            try:
                sp = splits.card(r["t"])
            except Exception:  # noqa: BLE001
                sp = None
            if sp:
                r["spl"] = sp
        former = []
        if otc:
            try:
                former = otc.former(_cfg, r["t"])
            except Exception:  # noqa: BLE001
                former = []
            if former:
                r["former"] = former
        shards[shard_of(key)][key] = r
        idx_s.append([r["t"], r["name"], r["verdict"]["label"], 1 if r["verdict"]["strong"] else 0, round(r["score"]),
                      1 if r["secs"] else 0, "|".join(f[0] for f in former), 1 if r.get("otc") else 0])
    for r in coins:
        key = "c:" + r["t"]
        shards[shard_of(key)][key] = r
        idx_c.append([r["t"], r["tk"], r["name"], r["verdict"]["label"], 1 if r["verdict"]["strong"] else 0, round(r["score"]),
                      r.get("rank") or 0])
    dump = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
    (APP_DATA / "s").mkdir(parents=True, exist_ok=True)
    for i, sh in enumerate(shards):
        (APP_DATA / "s" / f"{i}.json").write_text(dump(sh), encoding="utf-8")
    (APP_DATA / "search-index.json").write_text(dump({"generated": generated, "shards": SHARDS, "stocks": idx_s, "coins": idx_c}),
                                                encoding="utf-8")
    old = APP_DATA / "search.json"
    if old.exists():
        old.unlink()
    write_prices(generated, stocks, coins, extra)
    log(f"app feed: search index {len(idx_s)} stocks, {len(idx_c)} coins")


def refresh_prices(path: Path) -> int:
    """Cloud runs: bring an existing prices.json up to date in place - every stock from Nasdaq's screener (one request)
    and the top coins from CoinGecko (two requests). Returns how many rows changed."""
    import datetime as _dt
    try:
        j = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return 0
    rows, n = j.get("rows") or [], 0
    try:
        from .universe import nasdaq_screener
        nd = nasdaq_screener()
    except Exception as e:  # noqa: BLE001
        log(f"app feed: cloud stock prices failed ({e})"); nd = {}
    coins = {}
    try:
        from .util import http_get
        for page in (1, 2):
            for c in json.loads(http_get("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc"
                                         f"&per_page=250&page={page}&price_change_percentage=24h", timeout=40)):
                coins.setdefault((c.get("symbol") or "").upper(), c)
    except Exception as e:  # noqa: BLE001
        log(f"app feed: cloud coin prices failed ({e})")
    for r in rows:
        if r[4] == "s" and r[0] in nd and nd[r[0]].get("regularMarketPrice") is not None:
            d = nd[r[0]]; r[2] = d["regularMarketPrice"]; c = d.get("regularMarketChangePercent")
            r[3] = None if c is None else round(c, 2); n += 1
        elif r[4] == "c" and r[0].upper() in coins and coins[r[0].upper()].get("current_price") is not None:
            c = coins[r[0].upper()]; r[2] = c["current_price"]; ch = c.get("price_change_percentage_24h")
            r[3] = None if ch is None else round(ch, 2); n += 1
    if n:
        j["generated"] = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        path.write_text(json.dumps(j, ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")
    log(f"app feed: cloud refreshed {n} of {len(rows)} prices")
    return n


def write_prices(generated: str, stocks: list[dict], coins: list[dict], extra: list[dict] | None = None) -> None:
    """data/prices.json for the Markets search: [symbol, name, price, % change on the day, kind] for every stock and
    coin in the app (kind s = stock/ETF, c = coin, m = index, future or other market). Stock prices and day changes come
    from the bulk quote pull of this run; coins use their 24-hour change. Loaded only when the search box is used."""
    from . import DATA
    bulk = {}
    try:
        bulk = json.loads((DATA / "bulk_quotes.json").read_text(encoding="utf-8")).get("q", {})
    except Exception:  # noqa: BLE001
        pass
    rows, seen = [], set()
    mkt = re.compile(r"^\^|=F$|=X$|^DX-|-USD$|^000001\.SS$")       # indexes, futures, FX, coins: kind m; everything else is a stock/ETF
    for q in extra or []:                                    # header strip + each section's key names first
        if q.get("last") is not None and q["symbol"] not in seen:
            seen.add(q["symbol"])
            k = "m" if mkt.search(q["symbol"]) else "s"     # section stocks (IONQ, CRWD...) stay "s" so cards and the cloud refresh find them
            rows.append([q["symbol"], q.get("label") or q.get("name") or q["symbol"], q["last"], q.get("chg"), k])
    for r in stocks:
        if r["t"] in seen:
            continue
        b = bulk.get(r["t"]) or {}
        p = b.get("regularMarketPrice") or r.get("price")
        if p is None:
            continue
        seen.add(r["t"])
        c = b.get("regularMarketChangePercent")
        rows.append([r["t"], r["name"], p, None if c is None else round(c, 2), "s"])
    for t, b in bulk.items():                                 # any other listed symbol the app pulled a price for
        if t not in seen and b.get("regularMarketPrice") is not None:
            seen.add(t)
            c = b.get("regularMarketChangePercent")
            rows.append([t, b.get("shortName") or b.get("longName") or t, b["regularMarketPrice"],
                         None if c is None else round(c, 2), "s"])
    for r in coins:
        if r.get("price") is not None:
            rows.append([r["tk"], r["name"], r["price"], r.get("r1"), "c"])
    (APP_DATA / "prices.json").write_text(json.dumps({"generated": generated, "rows": rows}, ensure_ascii=False,
                                                     separators=(",", ":"), default=str), encoding="utf-8")
    log(f"app feed: prices for {len(rows)} assets")



# What each header price is "about": news is matched on the headline (and tagged tickers). Override per symbol with
# config "app_tape_news": {"CL=F": "regex", ...}.
TAPE_NEWS_KW = {
    "CL=F": r"\b(oil|crude|brent|wti|opec\+?|barrels?|refiner(y|ies)|petroleum|gasoline|diesel|hormuz|shale)\b",
    "GC=F": r"\b(gold|bullion|precious metals?)\b",
    "SI=F": r"\b(silver|precious metals?)\b",
    "NQ=F": r"\b(nasdaq|tech stocks|nvidia|apple|microsoft|alphabet|amazon|meta|magnificent seven|chip ?stocks|semiconductors?)\b",
    "ES=F": r"\b(s&p 500|s&p|wall street|stock market|us stocks|federal reserve|the fed|fed's|powell|fomc|us inflation|cpi|jobs report|nonfarm payrolls|treasury yields)\b",
    "YM=F": r"\b(dow|dow jones|blue[- ]chips?|wall street)\b",
    "BTC-USD": r"\b(bitcoin|btc|crypto(currency|currencies)?)\b",
    "ETH-USD": r"\b(ethereum|ether|eth)\b(?!\s+z[uü]rich)",
    "LINK-USD": r"\b(chainlink|link token|ccip)\b",
}


# retail price lists ("Gold rates today in Delhi"), horoscopes and similar pages that mention an asset but carry no news
TAPE_NOISE = re.compile(r"\b(rates? today|prices? today|bullion rates|per tola|tola\b|check (22|24)k|22k|24k|22 carat|24 carat|city[- ]wise|in (delhi|mumbai|chennai|"
                        r"kolkata|bengaluru|hyderabad|karachi|lahore|dubai) today|horoscope)\b", re.I)


NEWS_INDEX_EVERY = 3 * 3600


def write_news_index(con, cfg: dict, sec_of: dict, days: float = 7.0, keep: int = 5000) -> None:
    """data/news-index.json: the best-ranked stories of the last week (verified feeds + Google News, deduplicated,
    with outlet counts), searched by the app's asset sheet and search cards for news about one stock or coin.
    Rebuilt at most every 3 hours (ranking a week of stories takes a while)."""
    last = db.get_state(con, "news_index_at") or 0
    if time.time() - float(last) < NEWS_INDEX_EVERY and (APP_DATA / "news-index.json").exists():
        return
    t0 = time.time()
    ranked = rank_stories(db.articles_since(con, iso(utcnow() - dt.timedelta(days=days))), cfg, days)
    rows = []
    for s in ranked:
        if sec_of.get(s.get("theme")) == "deals_wire" and (s.get("coverage") or 1) < 2:
            continue
        pub = s.get("published")
        link = s.get("link") or s.get("url") or ""
        if "news.google.com" in link:      # long redirect links: the app links a Google News search for the headline instead
            link = ""
        rows.append([s["title"], link, s.get("source", ""), (iso(pub) or "")[:16] if pub else None,
                     s.get("coverage", 1), sec_of.get(s.get("theme"), "main"), 1 if s.get("rumor") else 0])
        if len(rows) >= keep:
            break
    tmp = APP_DATA / "news-index.json.tmp"
    tmp.write_text(json.dumps({"generated": iso(utcnow()), "rows": rows}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(APP_DATA / "news-index.json")
    db.set_state(con, "news_index_at", time.time())
    log(f"app feed: news index {len(rows)} stories ({time.time() - t0:.0f}s)")


def tape_news(con, cfg: dict, tape: list[dict], sec_of: dict, days: float = 3.0) -> dict:
    """For each header price: the most important stories of the last few days (ranked like the rest of the app) and,
    separately, rumours that carry real weight (several outlets, or a top-tier / specialist source). Ranking keeps
    rumours out of the main news; here they are listed on their own so traders still see them, clearly labelled."""
    patterns = {**TAPE_NEWS_KW, **(cfg.get("app_tape_news") or {})}
    items = [dict(a) for a in db.articles_since(con, iso(utcnow() - dt.timedelta(days=days)))]
    tiers = set(cfg["source_tiers"]["1"]) | set(cfg["source_tiers"]["2"]) | {f["name"] for f in cfg.get("feeds", [])}
    loose = {**cfg, "rumor_share": 1.0}                          # keep every rumour here; they are shown separately
    fresh_cut = utcnow() - dt.timedelta(hours=3)
    out = {}
    for q in tape:
        sym = q["symbol"]
        pat = patterns.get(sym)
        if not pat:
            continue
        rx = re.compile(pat, re.I)
        base = sym.split("-")[0].replace("=F", "").lstrip("^").upper()
        hits = [a for a in items if (rx.search(a.get("title") or "")
                or base in str(a.get("tickers") or "").upper().split(",")) and not TAPE_NOISE.search(a.get("title") or "")]
        if not hits:
            out[sym] = {"news": [], "rumors": [], "fresh": []}
            continue
        ranked = rank_stories(hits, loose, days)
        news = [s for s in ranked if not s.get("rumor") and s["score"] > 0][:8]
        rumors = [s for s in ranked if s.get("rumor") and rx.search(s.get("title") or "")
                  and s["score"] >= 4 and (s.get("coverage", 1) >= 2 or s.get("source") in tiers)][:4]
        # breaking: anything about this ticker in the last 3 hours, newest first, even from one outlet (spontaneous
        # posts), as long as the headline itself names it; unconfirmed ones keep their label
        fresh = sorted([s for s in ranked if s.get("published") and s["published"] >= fresh_cut and rx.search(s.get("title") or "")],
                       key=lambda s: s["published"], reverse=True)[:6]
        out[sym] = {"news": [{**_story(s, sec_of), "w": round(s["score"], 1)} for s in news],
                    "rumors": [{**_story(s, sec_of), "w": round(s["score"], 1)} for s in rumors],
                    "fresh": [{**_story(s, sec_of), "w": round(s["score"], 1)} for s in fresh]}
    return out


def build(cfg: dict, con, carry: dict | None = None, invest: bool = True) -> None:
    """carry = the last published feed (cloud runs): briefs, quotes and the Invest screen are taken from it when this
    machine has none of its own. invest=False skips the heavy Invest screen and search files and carries them over."""
    carry = carry or {}
    prev = {s["id"]: s for s in carry.get("sections", [])}
    from . import tracker   # imported here: tracker imports render, which the collect path doesn't otherwise need
    t0 = utcnow()
    sec_of = _section_of(cfg)
    since_iso = iso(utcnow() - dt.timedelta(hours=24))
    ranked = rank_stories(db.articles_since(con, since_iso), cfg, 1.0)
    ranked = [s for s in ranked if sec_of.get(s.get("theme")) != "deals_wire"]
    stream = sorted(ranked, key=lambda s: s["published"] or utcnow(), reverse=True)
    top, per = [], {}
    for s in ranked:                                     # balanced: at most 5 per section
        sec = sec_of.get(s["theme"], "main")
        if per.get(sec, 0) < 5:
            top.append(s)
            per[sec] = per.get(sec, 0) + 1
        if len(top) >= 30:
            break

    sections = []
    # app-only sections (no PDF reports): Important news across US + global markets (theme "global")
    app_only = {"global": {"label": "Important news", "periods": (), "snapshot_key": "global_snapshot"}}
    for sec, meta in list(app_only.items()) + list(docs.SECTIONS.items()):
        scfg = docs.section_cfg(cfg, sec)
        if not scfg["themes"]:
            continue
        matcher = Matcher(scfg)
        start = iso(utcnow() - dt.timedelta(days=3))
        items = []
        for t in scfg["themes"]:
            items += [dict(a) for a in db.articles_since(con, start, t["id"])]
        stories = rank_stories(items, cfg, 3.0)[:20]
        try:
            deals_ctx, _ = tracker.build(con, scfg, matcher, sec, per_type=40) if sec != "take_two" else ([], "")
        except Exception as e:  # noqa: BLE001
            log(f"app feed: tracker failed for {sec}: {e}")
            deals_ctx = []
        try:
            quotes = [{"symbol": q["symbol"], "name": q["name"], "last": q["last"],
                       "chg": None if q["chg_day"] is None else round(q["chg_day"] * 100, 2)}
                      for q in (fetch_live_quotes(cfg.get(meta["snapshot_key"]) or {}) if sec in app_only else docs.snapshot_quotes(cfg, sec))]
        except Exception as e:  # noqa: BLE001
            log(f"app feed: quotes failed for {sec}: {e}")
            quotes = []
        p = prev.get(sec, {})
        if not any(q["last"] is not None for q in quotes) and p.get("quotes"):
            quotes = p["quotes"]
        briefs = {**p.get("briefs", {}), **(_latest_briefs(sec) if sec in docs.SECTIONS else {})}   # app-only sections have no reports
        entry = {"id": sec, "label": meta["label"] or "Markets", "subtitle": SUBTITLES.get(sec, ""),
                 "periods": list(meta["periods"]), "briefs": briefs, "quotes": quotes,
                 "stories": [_story(s, sec_of) for s in stories], "deals": deals_ctx}
        if sec == "crypto_market":                       # the top-500 coin table for the section's Coins tab
            try:
                from . import cryptomarket
                rows = cryptomarket.top_rows(500)
                if rows:
                    entry["coins"] = rows
                elif p.get("coins"):
                    entry["coins"] = p["coins"]
            except Exception as e:  # noqa: BLE001
                log(f"app feed: crypto coins failed: {e}")
        if sec == "banks":
            try:
                from . import bankmoney
                entry["money"] = bankmoney.get()
            except Exception as e:  # noqa: BLE001
                log(f"app feed: bank money tracker failed: {e}")
                if p.get("money"):
                    entry["money"] = p["money"]
            try:                                   # BIS + central banks + tokenisation projects (pulse/bis.py)
                from . import bis
                entry["bis"] = bis.get()
                try:                               # tokenisation in the news: every source the app follows, last 14 days
                    tokrx = re.compile(r"tokeni[sz]|\btokenized\b|\bCBDC|central bank digital|stablecoin|deposit token|unified ledger|real[- ]world asset|\bRWA\b|"
                                       r"digital (?:euro|pound|dollar)|e-CNY|wholesale settlement|agor[aá]|mbridge|tokenised (?:fund|deposit|bond)|on-?chain (?:fund|treasur)", re.I)
                    arts = [dict(x) for x in db.articles_since(con, iso(utcnow() - dt.timedelta(days=14)))]
                    junk = re.compile(r"price today|price prediction|price analysis|live price|price chart|\bto (?:USD|USDT)\b|market cap", re.I)   # token price pages, not news
                    hits = [x for x in arts if tokrx.search(x.get("title") or "") and not junk.search(x.get("title") or "")]
                    entry["bis"]["news"] = [_story(x, sec_of) for x in rank_stories(hits, {**cfg, "rumor_share": 1.0}, 14.0)[:18]] if hits else []
                except Exception as e:  # noqa: BLE001
                    log(f"app feed: tokenisation news failed: {e}")
            except Exception as e:  # noqa: BLE001
                log(f"app feed: BIS tracker failed: {e}")
                if p.get("bis"):
                    entry["bis"] = p["bis"]
        sections.append(entry)

    tape = []
    if cfg.get("app_tape"):
        try:
            tape = [{"symbol": q["symbol"], "label": q["name"], "last": q["last"],
                     "chg": None if q["chg_day"] is None else round(q["chg_day"] * 100, 2)}
                    for q in fetch_live_quotes(cfg["app_tape"])]
        except Exception as e:  # noqa: BLE001
            log(f"app feed: header prices failed: {e}")
        if not any(q["last"] is not None for q in tape) and carry.get("tape"):
            tape = carry["tape"]
    try:
        tnews = tape_news(con, cfg, tape, sec_of)
    except Exception as e:  # noqa: BLE001
        log(f"app feed: header news failed: {e}")
        tnews = carry.get("tape_news") or {}
    try:
        write_news_index(con, cfg, sec_of)
    except Exception as e:  # noqa: BLE001
        log(f"app feed: news index failed: {e}")
    feed = {"generated": iso(utcnow()), "version": 1, "tape": tape, "tape_news": tnews,
            "live": {"top": [_story(s, sec_of) for s in top], "stream": [_story(s, sec_of) for s in stream[:150]]},
            "sections": sections}
    feed["invest_at"] = carry.get("invest_at")          # the Invest screen lives in data/invest.json (loaded on demand)
    if not invest and carry.get("invest") and not (APP_DATA / "invest.json").exists():   # older feed format: keep it
        feed["invest"] = carry["invest"]
    try:
        if not invest:
            raise _Skip
        from . import invest as inv
        feed["invest"] = inv.build(con, cfg, sections)
        coins = inv.build_crypto(con, cfg)
        feed["invest"]["crypto"] = [c for c in coins if c.get("tracked") or (c.get("mcap") or 0) >= 250e6][:150]
        # Markets search: header + section quotes, plus config "app_markets" (symbol -> full searchable name, e.g. the
        # E-mini futures); those names also replace the short header labels in the search list.
        names = cfg.get("app_markets") or {}
        _extra = [{**q, "label": names.get(q["symbol"]) or q.get("label")} for q in tape]
        _extra += [{**q, "label": names.get(q["symbol"]) or q["name"]} for s in sections for q in s["quotes"]]
        have = {q["symbol"] for q in _extra if q.get("last") is not None}
        missing = {k: v for k, v in names.items() if k not in have}
        if missing:
            try:
                _extra = [{"symbol": q["symbol"], "label": q["name"], "last": q["last"],
                           "chg": None if q["chg_day"] is None else round(q["chg_day"] * 100, 2)}
                          for q in fetch_live_quotes(missing)] + _extra
            except Exception as e:  # noqa: BLE001
                log(f"app feed: market prices failed: {e}")
        write_search(con, feed["generated"], feed["invest"].pop("search_stocks"), coins, _extra)
        APP_DATA.mkdir(parents=True, exist_ok=True)
        tmp_i = APP_DATA / "invest.json.tmp"
        tmp_i.write_text(json.dumps(feed.pop("invest"), ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")
        tmp_i.replace(APP_DATA / "invest.json")
        feed["invest_at"] = feed["generated"]
    except _Skip:
        pass
    except Exception as e:  # noqa: BLE001
        log(f"app feed: invest screen failed: {e}")
    APP_DATA.mkdir(parents=True, exist_ok=True)
    tmp = APP_DATA / "feed.json.tmp"
    tmp.write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")
    tmp.replace(APP_DATA / "feed.json")
    log(f"app feed: {len(feed['live']['stream'])} live stories, {len(sections)} sections "
        f"({(utcnow() - t0).total_seconds():.0f}s)")
