"""Data sources: niche RSS feeds, Google News, SEC EDGAR filings, Yahoo prices and analyst outlook."""
import concurrent.futures as cf
import datetime as dt
import email.utils
import http.cookiejar
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from . import DATA
from .util import UA_SEC, http_get, log, strip_html, utcnow

ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"


# ------------------------------------------------------------ company matching
class Matcher:
    """Tags text with tracked tickers and decides whether text is relevant to a theme."""

    def __init__(self, cfg: dict):
        self.companies = companies(cfg)
        self.alias_re = []
        for t, c in self.companies.items():
            names = [c["name"].split(" (")[0]] + c.get("aliases", [])
            pats = [re.escape(n) for n in names if n]
            if len(t) >= 3 and t.isalpha():
                pats.append(r"(?-i:" + re.escape(t) + r")")
            self.alias_re.append((t, re.compile(r"\b(?:" + "|".join(pats) + r")\b", re.I)))
        self.theme_re = {}
        self.theme_all = {}  # theme -> (core regex, [regex per required group]): text must hit core OR every group
        self.theme_excl = {th["id"]: re.compile(r"\b(?:" + "|".join(re.escape(k) for k in th["exclude_terms"]) + r")\b", re.I)
                           for th in cfg["themes"] if th.get("exclude_terms")}
        self.theme_gate = {}  # theme -> (top-tier regex, lower-tier regex, crucial-news regex)
        for th in cfg["themes"]:
            if th.get("match_all") or th.get("core_terms") or th.get("core_terms_file"):
                core, tks = list(th.get("core_terms") or []), []
                files = th.get("core_terms_file") or []
                for fn in ([files] if isinstance(files, str) else files):   # long generated lists (banks.py, cryptomarket.py)
                    n, k = _term_file(fn)
                    core += n
                    tks += k
                self.theme_all[th["id"]] = (
                    _either(_alt(core, re.I), _alt(tks, 0)),                 # tickers match in capitals only
                    [re.compile(r"\b(?:" + "|".join(re.escape(k) for k in grp) + r")\b", re.I) for grp in th.get("match_all") or []])
            gate = th.get("tier_gate")
            if gate:   # e.g. coins ranked 501-1,000: their news only counts when it's crucial
                n1, k1 = _term_file(gate["top_file"])
                n2, k2 = _term_file(gate["lower_file"])
                self.theme_gate[th["id"]] = (_either(_alt(n1, re.I), _alt(k1, 0)), _either(_alt(n2, re.I), _alt(k2, 0)),
                                             _alt(gate["crucial"], re.I))
            parts = []
            for kw in th.get("keywords", []):
                parts.append(r"(?-i:\b" + re.escape(kw) + r"\b)" if kw.isupper() else r"\b" + re.escape(kw))
            self.theme_re[th["id"]] = re.compile("|".join(parts), re.I) if parts else None

    def tickers(self, text: str) -> list[str]:
        return [t for t, rx in self.alias_re if rx.search(text)]

    def relevant(self, theme: str, text: str) -> bool:
        ex = self.theme_excl.get(theme)
        if ex and ex.search(text):
            return False
        gate = self.theme_gate.get(theme)
        if gate:
            top, lower, crucial = gate
            if lower.search(text) and not top.search(text):
                return bool(crucial and crucial.search(text))  # a lower-ranked coin counts only when something crucial happened
        if theme in self.theme_all:
            core, groups = self.theme_all[theme]
            return bool(core.search(text) or (groups and all(g.search(text) for g in groups)))
        rx = self.theme_re.get(theme)
        return bool((rx and rx.search(text)) or self.tickers(text))


def _term_file(fn: str) -> tuple[list, list]:
    """(names, tickers) from a generated term file: a plain list of names, or {"names": [...], "tickers": [...]}."""
    try:
        d = json.loads((DATA.parent / fn).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    return (d, []) if isinstance(d, list) else (d.get("names") or [], d.get("tickers") or [])


def _alt(words: list, flags):
    words = [w for w in words if w]
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b", flags) if words else None


class _either:
    """Two regexes (case-insensitive names, case-sensitive tickers) searched as one; empty = never matches."""
    def __init__(self, a, b):
        self.rx = [r for r in (a, b) if r]

    def search(self, text: str):
        for r in self.rx:
            m = r.search(text)
            if m:
                return m
        return None


def companies(cfg: dict) -> dict:
    """Operating companies (not ETFs, futures or indices) from the watchlists, with their theme."""
    out = {}
    for th in cfg["themes"]:
        for g in th["groups"]:
            for sym, name in g["symbols"].items():
                if sym.startswith("^") or "=" in sym or "ETF" in name or "." in sym or sym.endswith("-USD"):
                    continue
                out.setdefault(sym, {"name": name, "theme": th["id"], "aliases": cfg.get("aliases", {}).get(sym, [])})
    return out


# ------------------------------------------------------------ RSS / Atom
def _parse_date(s: str | None):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def parse_feed(raw: bytes) -> list[dict]:
    root = ET.fromstring(raw)
    out = []
    for it in root.iter("item"):
        src = it.find("source")
        out.append({"title": strip_html(it.findtext("title") or "", 300), "link": (it.findtext("link") or "").strip(),
                    "published": _parse_date(it.findtext("pubDate") or it.findtext(DC + "date")),
                    "summary": strip_html(it.findtext("description") or ""),
                    "source": (src.text or "").strip() if src is not None else ""})
    for it in root.iter(ATOM + "entry"):
        link = it.find(ATOM + "link")
        out.append({"title": strip_html(it.findtext(ATOM + "title") or "", 300),
                    "link": link.get("href", "") if link is not None else "",
                    "published": _parse_date(it.findtext(ATOM + "published") or it.findtext(ATOM + "updated")),
                    "summary": strip_html(it.findtext(ATOM + "summary") or it.findtext(ATOM + "content") or ""),
                    "source": ""})
    return [a for a in out if a["title"] and a["link"]]


def fetch_niche(cfg: dict, matcher: Matcher, max_age_days: float = 3) -> list[dict]:
    feeds = cfg["feeds"]
    cutoff = utcnow() - dt.timedelta(days=max_age_days)

    def one(f):
        try:
            items = parse_feed(http_get(f["url"], timeout=25, tries=2))
        except Exception as e:  # noqa: BLE001
            return f, [], str(e)[:80]
        keep = []
        for a in items:
            if a["published"] and a["published"] < cutoff:
                continue
            if a["published"] and a["published"] > utcnow() + dt.timedelta(hours=6):
                a["published"] = utcnow()  # some feeds post future dates
            text = a["title"] + " " + a["summary"]
            if f.get("filter") and not matcher.relevant(f["theme"], text):
                continue
            a.update(source=f["name"], theme=f["theme"], origin="niche", tickers=matcher.tickers(text))
            keep.append(a)
        if f.get("max_items"):
            keep = keep[:f["max_items"]]   # high-volume feeds (e.g. ransomware leak-site trackers)
        return f, keep, None

    out, failed = [], []
    with cf.ThreadPoolExecutor(12) as ex:
        for f, items, err in ex.map(one, feeds):
            out.extend(items)
            if err:
                failed.append(f["name"])
    if failed:
        log(f"niche feeds unavailable this run: {', '.join(failed)}")
    return out


def fetch_gnews_queries(queries: list, matcher: Matcher, window: str) -> list[dict]:
    """[[theme, query], ...] -> Google News stories (the header tickers' breaking-news searches). One at a time with a
    short pause, so these extra searches every run don't trip Google's rate limit."""
    import time as _t
    out = []
    for i, (t, q) in enumerate(queries):
        if i:
            _t.sleep(2.5)
        out.extend(fetch_gnews({}, matcher, window, jobs=[(t, q)]))
    return out


def fetch_gnews(cfg: dict, matcher: Matcher, window: str, themes: list[str] | None = None, jobs: list | None = None) -> list[dict]:
    if jobs is None:
        jobs = [(th["id"], q) for th in cfg["themes"] if not themes or th["id"] in themes for q in th["news_queries"]]

    def one(job):
        theme, q = job
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(f"{q} when:{window}")
               + "&hl=en-US&gl=US&ceid=US:en")
        try:
            items = parse_feed(http_get(url))
        except Exception as e:  # noqa: BLE001
            log(f"google news failed for {q!r}: {e}")
            return []
        for a in items:
            if a["source"] and a["title"].endswith(" - " + a["source"]):
                a["title"] = a["title"][: -len(a["source"]) - 3]
            a["summary"] = ""
            a.update(theme=theme, origin="gnews", tickers=matcher.tickers(a["title"]))
        return items

    out = []
    with cf.ThreadPoolExecutor(2) as ex:
        for items in ex.map(one, jobs):
            out.extend(items)
    return out


# ------------------------------------------------------------ SEC EDGAR
SEC_ITEMS = {
    "1.01": "material agreement", "1.02": "agreement terminated", "1.05": "cybersecurity incident",
    "2.01": "acquisition/disposition completed", "2.02": "results of operations", "2.03": "new debt obligation",
    "2.05": "restructuring / exit costs", "2.06": "impairment", "3.01": "delisting notice", "3.02": "unregistered share sale",
    "4.01": "auditor change", "5.02": "executive/director change", "5.03": "bylaw/charter change", "5.07": "shareholder vote",
    "7.01": "Reg FD disclosure", "8.01": "other material event", "9.01": "exhibits",
}
SEC_FORMS = {"8-K", "8-K/A", "6-K", "10-Q", "10-K", "20-F", "40-F", "S-1", "F-1", "425", "S-4", "F-4"}


def resolve_ciks(tickers: list[str], seed: dict) -> dict:
    """Ticker -> CIK, cached in data/cik_cache.json, resolved via EDGAR's entity search and verified."""
    path = DATA / "cik_cache.json"
    cache = {**seed, **(json.loads(path.read_text()) if path.exists() else {})}
    for t in tickers:
        if t in cache:
            continue
        try:
            hits = json.loads(http_get("https://efts.sec.gov/LATEST/search-index?keysTyped=" + urllib.parse.quote(t),
                                       ua=UA_SEC))["hits"]["hits"]
            for h in hits:
                if re.search(r"\(" + re.escape(t) + r"[,)]", h["_source"].get("entity", "")):
                    cache[t] = int(h["_id"])
                    break
            else:
                cache[t] = None
        except Exception as e:  # noqa: BLE001
            log(f"CIK lookup failed for {t}: {e}")
    DATA.mkdir(exist_ok=True)
    path.write_text(json.dumps(cache, indent=1))
    return cache


def fetch_filings(cfg: dict, days: int = 10) -> list[dict]:
    comps = companies(cfg)
    ciks = resolve_ciks(list(comps), cfg.get("sec_cik", {}))
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()

    def one(t):
        cik = ciks.get(t)
        if not cik:
            return []
        try:
            j = json.loads(http_get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", ua=UA_SEC))
        except Exception as e:  # noqa: BLE001
            log(f"SEC fetch failed for {t}: {e}")
            return []
        if t not in j.get("tickers", []):
            log(f"SEC CIK {cik} does not list {t}; skipping")
            return []
        r = j["filings"]["recent"]
        out = []
        for i, form in enumerate(r["form"]):
            if r["filingDate"][i] < since:
                break
            if form not in SEC_FORMS:
                continue
            items = [SEC_ITEMS.get(x.strip(), x.strip()) for x in (r.get("items", [""] * 999)[i] or "").split(",") if x.strip()]
            items = [x for x in items if x != "exhibits"]
            desc = r["primaryDocDescription"][i] or form
            acc = r["accessionNumber"][i]
            out.append({"accession": acc, "ticker": t, "form": form, "filed": r["filingDate"][i],
                        "description": (desc + (": " + "; ".join(items) if items else ""))[:300],
                        "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{r['primaryDocument'][i]}"})
        return out

    res = []
    with cf.ThreadPoolExecutor(4) as ex:  # SEC asks for <= 10 requests/second
        for items in ex.map(one, comps):
            res.extend(items)
    return res


# ------------------------------------------------------------ Yahoo prices + outlook
def fetch_quote(symbol: str, name: str, rng: str = "2y") -> dict:
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol)
           + f"?range={rng}&interval=1d")
    try:
        res = json.loads(http_get(url))["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        vols = q.get("volume") or [None] * len(q["close"])
        rows = [(t, c, v) for t, c, v in zip(res["timestamp"], q["close"], vols) if c is not None]
        if len(rows) < 30:
            raise ValueError("not enough history")
        meta = res["meta"]
        return {"symbol": symbol, "name": name, "rows": rows, "currency": meta.get("currency", ""),
                "as_of": meta.get("regularMarketTime") or rows[-1][0], "ok": True}
    except Exception as e:  # noqa: BLE001
        return {"symbol": symbol, "name": name, "ok": False, "error": str(e)[:120]}


def _raw(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d.get("raw") if isinstance(d, dict) else d


def _yahoo_session():
    """Opener + crumb for Yahoo's quoteSummary API, or (None, None) if unavailable."""
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    try:
        try:
            http_get("https://fc.yahoo.com", tries=1, opener=op)
        except Exception:  # noqa: BLE001  (404 is expected; it only sets a cookie)
            pass
        return op, http_get("https://query1.finance.yahoo.com/v1/test/getcrumb", opener=op).decode()
    except Exception as e:  # noqa: BLE001
        log(f"Yahoo quoteSummary unavailable: {e}")
        return None, None


def _summary(op, crumb: str, t: str, modules: str) -> dict:
    u = (f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{urllib.parse.quote(t)}"
         f"?modules={modules}&crumb={urllib.parse.quote(crumb)}")
    return json.loads(http_get(u, opener=op))["quoteSummary"]["result"][0]


def fetch_earnings(tickers: list[str]) -> dict:
    """Per company: last 4 quarters of EPS actual vs estimate (with report dates), quarterly revenue,
    and the next scheduled report with its EPS/revenue consensus range."""
    op, crumb = _yahoo_session()
    if not op:
        return {}

    def one(t):
        try:
            res = _summary(op, crumb, t, "earnings,calendarEvents")
        except Exception as e:  # noqa: BLE001
            return t, {"error": str(e)[:80]}
        e = res.get("earnings") or {}
        rev = {q.get("date"): _raw(q, "revenue") for q in (e.get("financialsChart") or {}).get("quarterly", [])}
        hist = []
        for q in (e.get("earningsChart") or {}).get("quarterly", []):
            act, est = _raw(q, "actual"), _raw(q, "estimate")
            hist.append({"cal_q": q.get("calendarQuarter") or q.get("date"), "fiscal_q": q.get("fiscalQuarter"),
                         "period_end": (q.get("periodEndDate") or {}).get("fmt"),
                         "reported": (q.get("reportedDate") or {}).get("fmt"),
                         "eps": act, "eps_est": est,
                         "surprise": ((act - est) / abs(est)) if act is not None and est else None,
                         "revenue": rev.get(q.get("date"))})
        cal = (res.get("calendarEvents") or {}).get("earnings") or {}
        ed = cal.get("earningsDate") or []
        nxt = {"date": ed[0]["fmt"] if ed else None, "estimated": cal.get("isEarningsDateEstimate"),
               "eps_avg": _raw(cal, "earningsAverage"), "eps_low": _raw(cal, "earningsLow"),
               "eps_high": _raw(cal, "earningsHigh"), "rev_avg": _raw(cal, "revenueAverage"),
               "rev_low": _raw(cal, "revenueLow"), "rev_high": _raw(cal, "revenueHigh")}
        return t, {"history": hist, "next": nxt}

    with cf.ThreadPoolExecutor(6) as ex:
        return dict(ex.map(one, tickers))


def fetch_live_quotes(symbols: dict) -> list[dict]:
    """Intraday last price vs previous close for a short list {symbol: name}."""
    def one(item):
        sym, name = item
        url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym) + "?range=1d&interval=15m")
        try:
            meta = json.loads(http_get(url, tries=2))["chart"]["result"][0]["meta"]
            last, prev = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
            return {"symbol": sym, "name": name, "last": last, "prev": prev,
                    "chg_day": (last / prev - 1) if last and prev else None, "as_of": meta.get("regularMarketTime")}
        except Exception:  # noqa: BLE001
            return {"symbol": sym, "name": name, "last": None, "prev": None, "chg_day": None, "as_of": None}

    with cf.ThreadPoolExecutor(6) as ex:
        return list(ex.map(one, symbols.items()))


def fetch_outlook(tickers: list[str]) -> dict:
    """Analyst view per company: next earnings date, EPS/revenue estimates, growth, targets, estimate revisions."""
    op, crumb = _yahoo_session()
    if not op:
        return {}

    def one(t):
        try:
            res = _summary(op, crumb, t, "calendarEvents,earningsTrend,financialData,price")
        except Exception as e:  # noqa: BLE001
            return t, {"error": str(e)[:80]}
        cal = res.get("calendarEvents", {}).get("earnings", {})
        fin = res.get("financialData", {})
        trend = {x["period"]: x for x in res.get("earningsTrend", {}).get("trend", [])}
        ed = cal.get("earningsDate") or []
        o = {
            "earnings_date": ed[0]["fmt"] if ed else None,
            "earnings_estimated": cal.get("isEarningsDateEstimate"),
            "price": _raw(fin, "currentPrice"),
            "target_mean": _raw(fin, "targetMeanPrice"), "target_high": _raw(fin, "targetHighPrice"),
            "target_low": _raw(fin, "targetLowPrice"), "rating": fin.get("recommendationKey"),
            "analysts": _raw(fin, "numberOfAnalystOpinions"),
            "revenue_growth_ttm": _raw(fin, "revenueGrowth"),
            "currency": (res.get("price") or {}).get("currency"),
        }
        for p, key in (("0q", "q0"), ("+1q", "q1"), ("0y", "y0"), ("+1y", "y1")):
            tr = trend.get(p, {})
            o[f"{key}_end"] = tr.get("endDate")
            o[f"{key}_eps"] = _raw(tr, "earningsEstimate", "avg")
            o[f"{key}_rev"] = _raw(tr, "revenueEstimate", "avg")
            o[f"{key}_growth"] = _raw(tr, "growth")
            o[f"{key}_eps_90d_ago"] = _raw(tr, "epsTrend", "90daysAgo")
            o[f"{key}_eps_30d_ago"] = _raw(tr, "epsTrend", "30daysAgo")
        return t, o

    with cf.ThreadPoolExecutor(6) as ex:
        return dict(ex.map(one, tickers))
