"""About each asset on the Invest search: what the company (or coin) does, what it's used for, its specialty in its
industry, and what makes it different from the others in that industry - for every stock, ETF and coin.

Two layers:
  1. Source description, for every asset quickly (no AI):
     - stocks / ETFs: Yahoo Finance quoteSummary assetProfile + fundProfile (business summary, sector, industry,
       website, employees, country; fund family and category for ETFs), with the crumb session the app already uses.
       Nasdaq's company profile (api.nasdaq.com, via curl) when Yahoo has nothing.
     - coins: CoinGecko /coins/<id> (the project's own description, categories, homepage, launch date, hashing
       algorithm). The free API allows ~30 calls a minute, so ~25 coins a run.
     Refreshed every 90 days (a business description rarely changes).
  2. "What sets it apart", written by Claude from the gathered text only (local runs; batched, several assets per
     call so it stays light on the user's usage limit): what it does in plain words, its use case, its specialty, the
     concrete things that make it different (scale, technology, patents, cost, network, market share... only when the
     text says so) and the competitors the text names. For stocks the text also includes the Competition section of
     the latest 10-K / 20-F / 40-F from SEC EDGAR, which is where companies themselves say how they compete; for coins
     the project's own description and categories. When the text doesn't support a difference, it says so instead of
     guessing. Biggest assets first; refreshed every 180 days.
Output: app/data/about/<0-39>.json shards ("s:<ticker>" / "c:<coingecko id>"), loaded by the app when a card opens.
CLI: python market_pulse.py about [sources N] | [ai N]"""
import datetime as dt
import html
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import DATA, ROOT
from .util import http_get, log

CACHE = DATA / "profiles"
ALL = CACHE / "all.json"
OUT = ROOT / "app" / "data" / "about"
SHARDS = 40
_LOCK = threading.Lock()
_MEM: dict = {}


def shard_of(key: str) -> int:          # same hash as the app's shardOf()
    h = 0
    for i, ch in enumerate(key):
        h = (h + (i + 1) * ord(ch)) % 100003
    return h % SHARDS


def _load() -> dict:
    if "a" not in _MEM:
        try:
            _MEM["a"] = json.loads(ALL.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _MEM["a"] = {}
    return _MEM["a"]


def _save(a: dict) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    try:                                                     # merge with what another run saved meanwhile (newest wins per field)
        disk = json.loads(ALL.read_text(encoding="utf-8"))
        for k, r in disk.items():
            mine = a.get(k)
            if not mine:
                a[k] = r
                continue
            if r.get("f", "") > mine.get("f", ""):
                mine.update({x: r[x] for x in r if x not in ("ai", "af")})
            if r.get("af", "") > mine.get("af", ""):
                mine["ai"], mine["af"] = r.get("ai"), r.get("af")
    except (OSError, ValueError):
        pass
    tmp = ALL.with_suffix(".tmp")
    tmp.write_text(json.dumps(a, separators=(",", ":")), encoding="utf-8")
    tmp.replace(ALL)


def _clean(t: str, n: int = 2400) -> str:
    t = html.unescape(re.sub(r"<[^>]+>", " ", t or "")).replace("Fffd", " • ")
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > n:
        cut = t[:n]
        t = cut[: cut.rfind(". ") + 1] if ". " in cut[n // 2:] else cut + "…"
    return t


# ------------------------------------------------------------ sources
def stock_source(t: str, op, crumb) -> dict | None:
    sym = t.replace(".", "-")
    u = ("https://query2.finance.yahoo.com/v10/finance/quoteSummary/" + urllib.parse.quote(sym) +
         "?modules=assetProfile,fundProfile,quoteType&crumb=" + urllib.parse.quote(crumb or ""))
    try:
        res = (json.loads(http_get(u, opener=op, timeout=30)).get("quoteSummary") or {}).get("result") or []
    except Exception as e:  # noqa: BLE001
        if "404" not in str(e):
            raise
        res = []
    if res:
        a = res[0].get("assetProfile") or {}
        fp = res[0].get("fundProfile") or {}
        qt = res[0].get("quoteType") or {}
        text = a.get("longBusinessSummary") or ""
        if text:
            return {"d": _clean(text), "src": "Yahoo Finance", "sector": a.get("sector") or fp.get("categoryName"), "industry": a.get("industry") or fp.get("family"),
                    "web": a.get("website"), "emp": a.get("fullTimeEmployees"), "country": a.get("country"), "city": a.get("city"),
                    "kind": "etf" if (qt.get("quoteType") == "ETF" or fp) else "stock"}
    raw = subprocess.run(["curl", "-s", "--max-time", "25", "-A", "Mozilla/5.0", "-H", "Accept: application/json",
                          f"https://api.nasdaq.com/api/company/{urllib.parse.quote(t)}/company-profile"], capture_output=True, timeout=40).stdout
    try:
        d = json.loads(raw).get("data") or {}
    except ValueError:
        d = {}
    text = ((d.get("CompanyDescription") or {}).get("value") or "")
    if text:
        return {"d": _clean(text), "src": "Nasdaq", "sector": (d.get("Sector") or {}).get("value"), "industry": (d.get("Industry") or {}).get("value"),
                "web": (d.get("CompanyUrl") or {}).get("value"), "kind": "stock"}
    return None


def coin_source(cid: str) -> dict | None:
    u = (f"https://api.coingecko.com/api/v3/coins/{urllib.parse.quote(cid)}?localization=false&tickers=false&market_data=false"
         "&community_data=false&developer_data=false&sparkline=false")
    j = json.loads(http_get(u, timeout=30))
    text = ((j.get("description") or {}).get("en") or "").strip()
    links = j.get("links") or {}
    web = next((h for h in (links.get("homepage") or []) if h), None)
    cats = [c for c in (j.get("categories") or []) if c][:6]
    return {"d": _clean(text) if text else "", "src": "CoinGecko", "cats": cats, "web": web, "launched": j.get("genesis_date"),
            "algo": j.get("hashing_algorithm"), "kind": "coin", "wp": (links.get("whitepaper") or "") if isinstance(links.get("whitepaper"), str) else ""}


def competition_text(t: str, ua: str) -> tuple[str, str]:
    """The business overview and 'Competition' section of the latest annual report (10-K / 20-F / 40-F): how the company
    itself says it competes. ('' , url) when there's no filing."""
    from .leaders import sec_docs
    for txt, url, _date, _form in sec_docs(t, ua, ("10-K", "20-F", "40-F")):
        over, comp = "", ""
        for m in re.finditer(r"Item\s*(?:1|4)\.?\s*(?:Business|Information on the Company)\b", txt, re.I):   # skip the table of contents
            seg = txt[m.end(): m.end() + 2600]
            if not re.search(r"Item\s*1A|Item\s*2\b|Risk Factors", seg[:600], re.I):
                over = seg
                break
        best = 0
        for m in re.finditer(r"\b(Competition|Competitive (?:Environment|Landscape|Strengths|Advantages?)|Our (?:Competitive )?Strengths)\b", txt):
            seg = txt[m.start(): m.start() + 3200]
            sc = len(re.findall(r"compet|advantage|differentiat|leader|largest|patent|proprietary|scale|market share|cost", seg, re.I))
            if sc > best and not re.search(r"Item\s*1A", seg[:300], re.I):
                best, comp = sc, seg
        return _clean(over, 2200) + ("\n\nCOMPETITION:\n" + _clean(comp, 3000) if comp else ""), url
    return "", ""


# ------------------------------------------------------------ AI layer
PROMPT = """You write the 'About' box on an investing app's card for each asset below, for everyday investors.
Use ONLY the text given for each asset. Never add facts, numbers, customers, products or competitors that its text does not state.
Plain, precise words; no hype, no advice, no price talk.

For each asset return one JSON object:
{"t": "<the ticker or id exactly as given>",
 "what": "1-2 sentences: what it does, concretely (products/services, who pays for them)",
 "use": "1-2 sentences: its use case - what customers or users actually use it for (for a coin: what the token is used for on its network; for a fund: what an investor would use it for)",
 "niche": "one line: its specialty inside its industry",
 "edge": ["2-4 short bullets: what makes it DIFFERENT from others in its industry - scale, technology, patents, cost position, network, licences, market share, distribution, switching costs - each one stated in the text, with the text's numbers when given"],
 "peers": ["competitors or comparable projects the text itself names, max 6"],
 "thin": true or false  (true when the text doesn't say enough to show a real difference; then keep "edge" to what little it supports or leave it empty)}

Return ONLY a JSON array of these objects, one per asset, in the same order."""


def ai_batch(items: list[dict]) -> dict:
    from .analysis import ask_claude, find_claude
    if not items or not find_claude() or os.environ.get("MP_ABOUT_NO_AI"):
        return {}
    body = PROMPT + "".join(f"\n===== ASSET {k + 1}: {x['key'].split(':', 1)[1]} | {x['name']} | {x['kind']}"
                            f"{' | ' + x['sector'] if x.get('sector') else ''}{' | ' + x['industry'] if x.get('industry') else ''}\nTEXT:\n{x['text'][:6500]}\n"
                            for k, x in enumerate(items))
    out = None
    for _attempt in range(2):
        out = ask_claude(body, timeout=420)
        if out and "[" in out:
            break
        time.sleep(15)
    m = re.search(r"\[.*\]", out or "", re.S)
    try:
        arr = json.loads(m.group(0)) if m else []
    except ValueError:
        return {}
    res, by = {}, {x["key"].split(":", 1)[1].upper(): x for x in items}
    for j in arr if isinstance(arr, list) else []:
        if not isinstance(j, dict):
            continue
        x = by.get(str(j.get("t") or "").upper())
        if not x:
            continue
        low = x["text"].lower()
        peers = [str(p)[:60] for p in (j.get("peers") or []) if p and str(p).split(" ")[0].lower().strip(".,") in low][:6]   # only names the text has
        res[x["key"]] = {"what": str(j.get("what") or "")[:420], "use": str(j.get("use") or "")[:420], "niche": str(j.get("niche") or "")[:200],
                         "edge": [str(e)[:240] for e in (j.get("edge") or []) if e][:4], "peers": peers, "thin": bool(j.get("thin"))}
    return res


# ------------------------------------------------------------ runs
def run_sources(stocks: list[str], coins: list[str], per_run: int = 300, coins_per_run: int = 25, max_age_days: int = 90, budget_s: int = 200) -> int:
    a = _load()
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    today = dt.date.today().isoformat()

    def stale(keys):
        return sorted((k for k in keys if k not in a or a[k].get("f", "") < cutoff), key=lambda k: (k in a, (a.get(k) or {}).get("f", "")))
    s_todo = stale(["s:" + t for t in stocks])[:per_run]
    c_todo = stale(["c:" + c for c in coins])[:coins_per_run]
    t_end = time.time() + budget_s
    n = [0, 0]
    if s_todo:
        from .sources import _yahoo_session
        op, crumb = _yahoo_session()

        def one(k):
            if time.time() > t_end:
                return
            try:
                rec = stock_source(k[2:], op, crumb) or {"none": 1}
            except Exception as e:  # noqa: BLE001
                n[1] += 1
                if n[1] <= 3:
                    log(f"about: {k} failed: {e}")
                return
            rec["f"] = today
            with _LOCK:
                old = a.get(k) or {}
                if old.get("ai"):
                    rec["ai"], rec["af"] = old["ai"], old.get("af")
                a[k] = rec
                n[0] += 1
            time.sleep(0.2)
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(one, s_todo))
    for k in c_todo:
        if time.time() > t_end:
            break
        try:
            rec = coin_source(k[2:])
        except Exception as e:  # noqa: BLE001
            if "429" in str(e):
                log("about: CoinGecko rate limit; coins continue next run")
                break
            rec = {"none": 1} if "404" in str(e) else None
        if rec is None:
            continue
        rec["f"] = today
        old = a.get(k) or {}
        if old.get("ai"):
            rec["ai"], rec["af"] = old["ai"], old.get("af")
        a[k] = rec
        n[0] += 1
        time.sleep(2.2)
    _save(a)
    have = sum(1 for r in a.values() if r.get("d"))
    log(f"about: {n[0]} descriptions fetched ({n[1]} failed), {have} assets described")
    return have


def run_ai(order: list[tuple[str, str]], cfg: dict, per_run: int = 8, batch: int = 8, max_age_days: int = 180, budget_s: int = 600) -> int:
    """order = [(key, name)] biggest first. Writes 'what sets it apart' for up to per_run assets that have source text."""
    from .analysis import find_claude
    if not find_claude() or os.environ.get("MP_ABOUT_NO_AI"):
        return 0
    a = _load()
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    todo = [(k, nm) for k, nm in order if (a.get(k) or {}).get("d") and (a[k].get("af") or "") < cutoff][:per_run]
    if not todo:
        return 0
    ua = None
    try:
        from .sec13f import _ua
        ua = _ua(cfg)
    except Exception:  # noqa: BLE001
        pass
    t_end = time.time() + budget_s
    items = []
    for k, nm in todo:
        r = a[k]
        text = r["d"]
        if r.get("cats"):
            text += "\nCATEGORIES: " + ", ".join(r["cats"])
        if r.get("algo"):
            text += "\nCONSENSUS / HASHING: " + r["algo"]
        if k.startswith("s:") and r.get("kind") != "etf" and ua and time.time() < t_end:
            try:
                comp, url = competition_text(k[2:], ua)
                if comp:
                    text += "\n\nFROM THE ANNUAL REPORT (" + url + "):\n" + comp
                    r["sec"] = url
            except Exception as e:  # noqa: BLE001
                log(f"about: {k} annual report failed: {e}")
        items.append({"key": k, "name": nm, "kind": r.get("kind") or ("coin" if k.startswith("c:") else "stock"),
                      "sector": r.get("sector"), "industry": r.get("industry"), "text": text})
    done = 0
    today = dt.date.today().isoformat()
    for i in range(0, len(items), batch):
        part = items[i:i + batch]
        res = ai_batch(part)
        for x in part:
            if x["key"] in res:
                a[x["key"]]["ai"], a[x["key"]]["af"] = res[x["key"]], today
                done += 1
    _save(a)
    n_ai = sum(1 for r in a.values() if r.get("ai"))
    log(f"about: {done} 'what sets it apart' written, {n_ai} assets have one")
    return done


def write_shards() -> int:
    a = _load()
    shards = [dict() for _ in range(SHARDS)]
    n = 0
    for k, r in a.items():
        if r.get("none") and not r.get("ai"):
            continue
        rec = {x: r[x] for x in ("d", "src", "sector", "industry", "web", "emp", "country", "city", "cats", "launched", "algo", "kind", "wp", "sec", "ai", "af", "f") if r.get(x)}
        shards[shard_of(k)][k] = rec
        n += 1
    OUT.mkdir(parents=True, exist_ok=True)
    for i, sh in enumerate(shards):
        (OUT / f"{i}.json").write_text(json.dumps(sh, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return n


def run(cfg: dict, budget_s: int = 300) -> None:
    """One collect run: fetch source descriptions for the stalest assets, write a batch of 'what sets it apart', shards."""
    try:
        si = json.loads((ROOT / "app" / "data" / "search-index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    stocks = [r[0] for r in si.get("stocks") or []]
    coins = [r[0] for r in sorted(si.get("coins") or [], key=lambda r: r[6] if len(r) > 6 and r[6] else 99999)]   # by market-cap rank
    run_sources(stocks, coins, per_run=int(cfg.get("about_per_run", 300)), coins_per_run=int(cfg.get("about_coins_per_run", 25)), budget_s=int(budget_s * 0.5))
    order = _priority(si)
    try:
        run_ai(order, cfg, per_run=int(cfg.get("about_ai_per_run", 8)), budget_s=int(budget_s * 0.5))
    except Exception as e:  # noqa: BLE001
        log(f"about: AI step failed: {e}")
    write_shards()


def _priority(si: dict) -> list[tuple[str, str]]:
    """Biggest first: stocks by market cap (from the search shards' records), coins by rank, interleaved 3:1."""
    caps = {}
    for f in (ROOT / "app" / "data" / "s").glob("*.json"):
        try:
            for k, r in json.loads(f.read_text(encoding="utf-8")).items():
                if k.startswith("s:"):
                    caps[k] = r.get("mcap") or r.get("aum") or 0
        except (OSError, ValueError):
            continue
    st = sorted((("s:" + r[0], r[1]) for r in si.get("stocks") or []), key=lambda x: -(caps.get(x[0]) or 0))
    co = [("c:" + r[0], r[2]) for r in sorted(si.get("coins") or [], key=lambda r: r[6] if len(r) > 6 and r[6] else 99999)]
    out, i, j = [], 0, 0
    while i < len(st) or j < len(co):
        out.extend(st[i:i + 3]); i += 3
        if j < len(co):
            out.append(co[j]); j += 1
    return out
