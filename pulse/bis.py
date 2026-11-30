"""BIS tracker for the Banks section (2026-11-29): what the Bank for International Settlements and the central banks it
serves are doing, reporting and building - with tokenisation / blockchain / CBDC / stablecoin work flagged.

Sources (found with precise digging; all public, official, no keys):
  - BIS statistics API (stats.bis.org/api/v1, SDMX, CSV): central bank policy rates (WS_CBPOL), central bank total
    assets (WS_CBTA, how much each central bank holds = what it has been buying), credit-to-GDP gaps (WS_CREDIT_GAP,
    the BIS early-warning indicator for banking crises; above 10 points has preceded most crises), and global liquidity
    (WS_GLI: US dollar credit to borrowers outside the US).
  - BIS RSS feeds (bis.org/doclist/*.rss): press releases, BIS management speeches, central bankers' speeches.
  - BIS Innovation Hub project pages (bis.org/project/<name>, found through bis.org/sitemap.xml): every project with
    its status (ongoing / concluded / closed), centre and summary; tokenisation, DLT, CBDC and stablecoin work flagged.
  - Project Agorá (bis.org/project/agora, updated 27 May 2026): the tokenised correspondent-banking project with seven
    central banks and 40+ private firms; the banks that settled real-value transactions in July 2026 are listed below.

Cached in data/bis.json: feeds every run (cheap), statistics every 12 hours, project pages every 7 days.
"""
import csv
import datetime as dt
import html
import io
import json
import re
import time

from . import DATA
from .util import http_get, log

CACHE = DATA / "bis.json"
UA = "MarketPulse/2.0 (personal research)"
API = "https://stats.bis.org/api/v1/data/"
FEEDS = [("press", "BIS press release", "https://www.bis.org/doclist/all_pressrels.rss"),
         ("mgmt", "BIS management speech", "https://www.bis.org/doclist/mgmtspeeches.rss"),
         ("cb", "Central bank speech", "https://www.bis.org/doclist/cbspeeches.rss")]
CHAIN = re.compile(r"tokeni[sz]|blockchain|distributed ledger|\bDLT\b|\bCBDC|central bank digital|stablecoin|crypto|digital asset|"
                   r"unified ledger|programmab|smart contract|agor[aá]|mbridge|deposit token|digital euro|digital pound|e-?CNY|wholesale settlement",
                   re.I)
KNOWN_PROJECTS = ['agora', 'aise', 'aperta', 'atlas', 'aurora', 'aurum', 'aurum-2', 'danu', 'dtf', 'dunbar', 'dynamo', 'ellipse', 'ellipse-dkp', 'fusse', 'gaia', 'genesis-1', 'genesis-2', 'ginagado', 'helvetia', 'hertha', 'icebreaker', 'insight', 'inuksuit', 'jura', 'keystone', 'leap', 'linkagex', 'logos', 'mandala', 'mariana', 'mbridge', 'meridian', 'meridian-fx', 'nadim', 'neo', 'nexus', 'ngfs', 'noor', 'pine', 'polaris', 'promissa', 'pyxtrial', 'raven', 'rialto', 'rio', 'rosalind', 'sdmx-blockchain', 'sdmx-dg', 'sdmx-fmr', 'sela', 'spectrum', 'symbiosis', 'tamga', 'titus', 'tourbillon', 'viridis']   # bis.org/project/*, 2026-11-29

AREAS = {"US": "Federal Reserve (US)", "XM": "European Central Bank", "GB": "Bank of England", "JP": "Bank of Japan",
         "CH": "Swiss National Bank", "CN": "People's Bank of China"}
AGORA_RVT = {"central_banks": ["Bank of England", "Bank of France (for the Eurosystem)", "Bank of Japan", "Bank of Korea", "Swiss National Bank"],
             "banks": ["Basler Kantonalbank", "BNP Paribas", "BNY", "CaixaBank", "Citi", "Deutsche Bank", "Eurex Clearing", "Hana Bank",
                       "JPMorgan Chase", "KB Kookmin Bank", "Lloyds Banking Group", "Mizuho Bank", "MUFG Bank", "NatWest Group", "NongHyup Bank",
                       "PostFinance", "Shinhan Bank", "Standard Chartered", "Sumitomo Mitsui Banking Corp.", "TD Bank", "UBS", "Woori Bank"],
             "facts": ["Real-value testing in July 2026: 28 banks and central banks settled about CHF 800,000 across CHF, EUR, GBP, JPY, KRW and USD.",
                       "Tokenised central bank reserves plus tokenised commercial bank deposits on one shared, programmable platform (atomic settlement).",
                       "Operational facilitator SIX; technology provider Kaleido. Next: more real-value testing and a bigger private-sector role."],
             "url": "https://www.bis.org/project/agora", "as_of": "2026-05-27 (page), RVT July 2026"}


def _t(x: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", x or ""))).strip()


# ------------------------------------------------------------ statistics
def _csv(path: str, n: int = 5) -> list[dict]:
    raw = http_get(f"{API}{path}/all?lastNObservations={n}&format=csv", timeout=60, ua=UA).decode("utf-8", "replace")
    return list(csv.DictReader(io.StringIO(raw)))


def stats() -> dict:
    out = {}
    try:
        rows = _csv("WS_CBPOL/M.US+XM+GB+JP+CH+CN", 13)
        by: dict = {}
        for r in rows:
            by.setdefault(r["REF_AREA"], []).append((r["TIME_PERIOD"], float(r["OBS_VALUE"])))
        out["rates"] = [{"area": a, "name": AREAS.get(a, a), "rate": v[-1][1], "date": v[-1][0], "chg_1y": round(v[-1][1] - v[0][1], 2) if len(v) > 1 else None}
                        for a, v in ((a, sorted(v)) for a, v in by.items())]
    except Exception as e:  # noqa: BLE001
        log(f"bis: policy rates failed: {e}")
    try:
        rows = _csv("WS_CBTA/Q.US+XM+GB+JP+CH+CN.B.USD", 5)
        by = {}
        for r in rows:
            if r.get("OBS_VALUE"):
                mult = int(r.get("UNIT_MULT") or 0)
                by.setdefault(r["REF_AREA"], []).append((r["TIME_PERIOD"], float(r["OBS_VALUE"]) * 10 ** mult))
        out["assets"] = []
        for a, v in by.items():
            v.sort()
            out["assets"].append({"area": a, "name": AREAS.get(a, a), "usd": v[-1][1], "date": v[-1][0],
                                  "chg_1y_pct": round((v[-1][1] / v[0][1] - 1) * 100, 1) if len(v) >= 5 and v[0][1] else None})
    except Exception as e:  # noqa: BLE001
        log(f"bis: central bank assets failed: {e}")
    try:
        rows = _csv("WS_CREDIT_GAP/Q.US+XM+GB+JP+CN+CH.P.A.C", 2)
        by = {}
        for r in rows:
            if r.get("OBS_VALUE"):
                by.setdefault(r["BORROWERS_CTY"], []).append((r["TIME_PERIOD"], float(r["OBS_VALUE"])))
        out["gaps"] = [{"area": a, "name": AREAS.get(a, a).replace("Federal Reserve (US)", "United States").replace("European Central Bank", "Euro area")
                        .replace("Bank of England", "United Kingdom").replace("Bank of Japan", "Japan").replace("Swiss National Bank", "Switzerland")
                        .replace("People's Bank of China", "China"), "gap": round(sorted(v)[-1][1], 1), "date": sorted(v)[-1][0]} for a, v in by.items()]
    except Exception as e:  # noqa: BLE001
        log(f"bis: credit gaps failed: {e}")
    try:
        rows = _csv("WS_GLI/Q.USD.3P.N.A.I.B.USD", 5)
        v = sorted((r["TIME_PERIOD"], float(r["OBS_VALUE"]) * 10 ** int(r.get("UNIT_MULT") or 0)) for r in rows if r.get("OBS_VALUE"))
        if v:
            out["gli"] = {"usd": v[-1][1], "date": v[-1][0], "chg_1y_pct": round((v[-1][1] / v[0][1] - 1) * 100, 1) if len(v) >= 5 else None}
    except Exception as e:  # noqa: BLE001
        log(f"bis: global liquidity failed: {e}")
    return out


# ------------------------------------------------------------ feeds
def feeds() -> list[dict]:
    items = []
    for kind, label, url in FEEDS:
        try:
            raw = http_get(url, timeout=40, ua=UA).decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            log(f"bis: feed {kind} failed: {e}")
            continue
        for it in re.findall(r"<item\b.*?</item>", raw, re.S)[:40]:
            g = lambda tag: _t((re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", it, re.S) or [None, ""])[1])
            title, link, date, desc = g("title"), g("link"), g("dc:date")[:10], g("description")
            if not title or not link:
                continue
            items.append({"k": kind, "kind": label, "t": title, "u": link, "d": date, "s": desc[:300],
                          "chain": bool(CHAIN.search(title + " " + desc))})
    items.sort(key=lambda x: x["d"], reverse=True)
    return items


# ------------------------------------------------------------ Innovation Hub projects
def projects(prev: list | None) -> list[dict]:
    urls = set("https://www.bis.org/project/" + n for n in KNOWN_PROJECTS)
    try:                                       # new projects: the sitemap (an index of sub-sitemaps)
        sm = http_get("https://www.bis.org/sitemap.xml", timeout=60, ua=UA).decode("utf-8", "replace")
        subs = re.findall(r"<loc>\s*(https://www\.bis\.org/[^<]*sitemap[^<]*\.xml)\s*</loc>", sm)
        for x in [sm] + [http_get(u, timeout=60, ua=UA).decode("utf-8", "replace") for u in subs[:30]]:
            urls.update(re.findall(r"https://www\.bis\.org/project/[a-z0-9\-]+(?=\s*<)", x))
    except Exception as e:  # noqa: BLE001
        log(f"bis: sitemap failed: {e}")
    urls = sorted(urls)
    if not urls:
        return prev or []
    out = []
    for u in urls:
        try:
            s = http_get(u, timeout=40, ua=UA).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        time.sleep(0.3)

        def field(lab):
            i = s.find(">" + lab + "<")
            if i < 0:
                return ""
            seg = _t(s[i:i + 500].rsplit("<", 1)[0])[len(lab) + 1:].strip()
            seg = re.split(r"\s(?:Partners|Topics?|Share)", seg)[0]
            return re.split(r"\s(?:Type|Status|Centre|Last updated|Topics?)\s", " " + seg + " ")[1 if seg.startswith(" ") else 0].strip()[:80] if seg else ""
        title = _t((re.search(r"<h1[^>]*>(.*?)</h1>", s, re.S) or [None, ""])[1])
        tag = (re.search(r'<meta name="description" content="([^"]*)"', s) or [None, ""])[1]
        body = _t(" ".join(re.findall(r"<p>(.*?)</p>", s, re.S)[:6]))
        out.append({"u": u, "n": title or u.rsplit("/", 1)[-1], "tag": html.unescape(tag)[:160], "status": field("Status"), "centre": field("Centre"),
                    "updated": field("Last updated"), "sum": body[:420], "chain": bool(CHAIN.search(title + " " + tag + " " + body))})
    return out


def get(force: bool = False) -> dict:
    cached = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    now = time.time()
    try:
        cached["feeds"] = feeds() or cached.get("feeds", [])
        if force or now - cached.get("stats_at", 0) > 12 * 3600:
            st = stats()
            if st:
                cached.update(stats=st, stats_at=now)
        if force or now - cached.get("proj_at", 0) > 7 * 86400:
            pr = projects(cached.get("projects"))
            if pr:
                cached.update(projects=pr, proj_at=now)
        CACHE.write_text(json.dumps(cached), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log(f"bis: update failed: {e}")
    pr = cached.get("projects") or []
    order = {"Ongoing": 0, "Concluded": 1, "Closed": 2}
    pr = sorted(pr, key=lambda p: (not p.get("chain"), order.get(p.get("status"), 3), p.get("n")))
    return {"stats": cached.get("stats", {}), "feeds": (cached.get("feeds") or [])[:60], "projects": pr, "agora": AGORA_RVT,
            "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")}
