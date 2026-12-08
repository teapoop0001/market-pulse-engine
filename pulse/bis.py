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


def _fix(t: str) -> str:
    """Undo double-encoded text ("AgorÃ¡" -> "Agorá")."""
    if t and ("Ã" in t or "â€" in t):
        try:
            return t.encode("cp1252").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                return t.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
    return t


def _dec(raw: bytes) -> str:
    """BIS pages are mostly UTF-8 but some are Windows-1252."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


# Plain-English notes on tokenisation (shown above the BIS tokenisation work; written from the BIS's own descriptions)
EXPLAIN = [
    ["Tokenisation", "Putting money or an asset (a deposit, a bond, a fund share) on a programmable ledger as a digital token. The token can move, settle and carry rules (who may hold it, when it pays) in one step instead of passing through several back-office systems."],
    ["Tokenised deposits", "Ordinary bank deposits issued as tokens by a regulated bank. Still a claim on that bank, still covered by its regulation: the BIS's preferred way to bring commercial bank money onto new ledgers (Project Agorá tests exactly this)."],
    ["Wholesale CBDC", "Central bank money in token form for banks only (not the public). It lets tokenised payments between banks settle in the safest money there is, the same role central bank reserves play today."],
    ["Unified ledger", "The BIS idea of one shared, programmable platform holding central bank money, tokenised deposits and tokenised assets together, so a payment and the asset it buys can settle at the same moment (no settlement risk, far faster cross-border payments)."],
    ["Stablecoins", "Tokens issued by private firms that promise one dollar (or euro) each, backed by reserves such as Treasury bills. The BIS's view: useful for crypto markets but weak as money (not always worth par, not regulated like banks), which is why it pushes tokenised deposits instead."],
    ["Tokenised Treasuries and funds", "Money-market and Treasury funds whose shares are tokens (BlackRock BUIDL, Franklin BENJI, Ondo...). Large holders of stablecoin reserves and the fastest-growing piece of tokenised real-world assets."],
    ["Why it matters for markets", "Faster, cheaper settlement shifts how banks hold liquidity and collateral; stablecoin issuers are now big buyers of short-term Treasuries; and the banks in these pilots (JPMorgan, Citi, BNY, HSBC, UBS...) are positioning for fee and custody business on the new rails."],
]


# the best-known tokenised funds and tokenised gold (CoinGecko ids): Treasury / money-market funds issued as tokens
TOKEN_FUNDS = [("blackrock-usd-institutional-digital-liquidity-fund", "BlackRock BUIDL", "Treasury fund"),
               ("ondo-us-dollar-yield", "Ondo US Dollar Yield", "Treasury note"),
               ("ousg", "Ondo Short-Term US Treasuries", "Treasury fund"),
               ("hashnote-usyc", "Circle / Hashnote USYC", "Treasury fund"),
               ("superstate-short-duration-us-government-securities-fund-ustb", "Superstate USTB", "Treasury fund"),
               ("spiko-us-t-bills-money-market-fund", "Spiko US T-Bills", "Money-market fund"),
               ("franklin-onchain-u-s-government-money-fund", "Franklin BENJI", "Money-market fund"),
               ("tether-gold", "Tether Gold", "Tokenised gold"),
               ("pax-gold", "Paxos Gold", "Tokenised gold"),
               ("matrixdock-gold", "Matrixdock Gold", "Tokenised gold")]


def tokenised(prev: dict | None) -> dict:
    """Live size of tokenised money and assets (DefiLlama's free data): stablecoin supply and the largest tokenised
    real-world-asset funds."""
    out = {}
    try:
        j = json.loads(http_get("https://stablecoins.llama.fi/stablecoins?includePrices=false", timeout=60, ua=UA))
        rows = []
        for c in j.get("peggedAssets", []):
            amt = (c.get("circulating") or {}).get("peggedUSD") or 0
            prev_amt = (c.get("circulatingPrevMonth") or {}).get("peggedUSD") or 0
            if amt > 0:
                rows.append({"n": c.get("name"), "sym": c.get("symbol"), "usd": amt, "m1": round((amt / prev_amt - 1) * 100, 1) if prev_amt else None})
        rows.sort(key=lambda r: -r["usd"])
        tot = sum(r["usd"] for r in rows); tot_prev = sum((r["usd"] / (1 + r["m1"] / 100)) if r["m1"] is not None else r["usd"] for r in rows)
        out["stable"] = {"total": tot, "m1": round((tot / tot_prev - 1) * 100, 1) if tot_prev else None, "top": rows[:6], "n": len(rows)}
    except Exception as e:  # noqa: BLE001
        log(f"bis: stablecoins failed: {e}")
        if prev and prev.get("stable"):
            out["stable"] = prev["stable"]
    try:                                       # tokenised funds and gold: market value of each token (CoinGecko, one request)
        ids = ",".join(k for k, _, _ in TOKEN_FUNDS)
        j = json.loads(http_get("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&price_change_percentage=30d&ids=" + ids, timeout=40, ua=UA))
        by = {c["id"]: c for c in j if isinstance(c, dict)}
        rows = []
        for k, name, kind in TOKEN_FUNDS:
            c = by.get(k)
            if c and (c.get("market_cap") or 0) > 1e6:
                rows.append({"n": name, "sym": (c.get("symbol") or "").upper(), "kind": kind, "usd": c["market_cap"]})
        rows.sort(key=lambda r: -r["usd"])
        if rows:
            out["rwa"] = {"total": sum(r["usd"] for r in rows), "n": len(rows), "top": rows}
    except Exception as e:  # noqa: BLE001
        log(f"bis: tokenised funds failed: {e}")
    if not out.get("rwa") and prev and prev.get("rwa"):
        out["rwa"] = prev["rwa"]
    out["at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    return out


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
            s = _dec(http_get(u, timeout=40, ua=UA))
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
        ci = s.find(">Centre<")                   # a project can run in several Innovation Hub centres
        centres = []
        if ci >= 0:                            # "Centre Eurosystem Centre London Centre Swiss Centre ..." -> each name
            for part in _t(s[ci:ci + 900]).split("Centre")[1:]:
                part = part.strip()
                if not part or len(part) > 26 or not re.fullmatch(r"[A-Z][A-Za-z ]+", part):
                    break
                centres.append(part + " Centre")
        centres = list(dict.fromkeys(centres))[:6]
        out.append({"u": u, "n": _fix(title) or u.rsplit("/", 1)[-1], "tag": _fix(html.unescape(tag))[:160], "status": field("Status"), "centre": field("Centre"),
                    "centres": centres, "updated": field("Last updated"), "sum": _fix(body)[:600], "chain": bool(CHAIN.search(title + " " + tag + " " + body))})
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
        if force or now - cached.get("tok_at", 0) > 6 * 3600:       # tokenised money / assets: four times a day
            tk = tokenised(cached.get("tok"))
            if tk.get("stable") or tk.get("rwa"):
                cached.update(tok=tk, tok_at=now)
        if force or now - cached.get("proj_at", 0) > 7 * 86400 or any("centres" not in p or any(" Centre " in c for c in p.get("centres") or []) for p in cached.get("projects") or []):
            pr = projects(cached.get("projects"))
            if pr:
                cached.update(projects=pr, proj_at=now)
        CACHE.write_text(json.dumps(cached), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log(f"bis: update failed: {e}")
    pr = [dict(p, n=_fix(p.get("n", "")), tag=_fix(p.get("tag", "")), sum=_fix(p.get("sum", ""))) for p in cached.get("projects") or []]
    order = {"Ongoing": 0, "Concluded": 1, "Closed": 2}
    pr = sorted(pr, key=lambda p: (not p.get("chain"), order.get(p.get("status"), 3), p.get("n")))
    return {"stats": cached.get("stats", {}), "feeds": (cached.get("feeds") or [])[:60], "projects": pr, "agora": AGORA_RVT,
            "tok": cached.get("tok") or {}, "explain": EXPLAIN,
            "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")}
