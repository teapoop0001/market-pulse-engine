"""Banks: data for the "Bank Collapses & Breaches" section and the separate "Bank Ownership & Tiers" report.

Sources (all public, no key needed):
  FDIC BankFind API   every active US bank with total assets >= $5B, its parent holding company, and every US bank failure
  FSB                 the annual list of global systemically important banks (G-SIBs) and their buckets, read from the
                      official PDF each November (cached in data/gsib.json)
  Yahoo Finance       share prices and the largest institutional shareholders of listed banks
"""
import datetime as dt
import io
import json
import re
import urllib.parse

from . import DATA, REPORTS
from .render import E
from .util import http_get, log

FDIC = "https://api.fdic.gov/banks"
MIN_ASSETS_K = 5_000_000            # FDIC reports assets in $ thousands: 5,000,000 = $5 billion
NAMES_FILE = DATA / "banks_5b_names.json"
LIST_FILE = DATA / "banks_5b.json"
GSIB_FILE = DATA / "gsib.json"

# names that would match unrelated news on their own
_GENERIC = re.compile(r"^(first|the|bank|national|citizens|community|united|american|peoples|state|home|first national)\b.{0,12}$", re.I)
US_GSIB_PARENTS = {"JPMORGAN": "JPMorgan Chase", "BANK OF AMERICA": "Bank of America", "CITIGROUP": "Citigroup",
                   "WELLS FARGO": "Wells Fargo", "GOLDMAN SACHS": "Goldman Sachs", "MORGAN STANLEY": "Morgan Stanley",
                   "BANK OF NEW YORK MELLON": "BNY", "BANK OF NY MELLON": "BNY", "STATE STREET": "State Street"}


# ------------------------------------------------------------ FDIC
def _fdic(path: str, params: dict) -> list[dict]:
    d = json.loads(http_get(f"{FDIC}/{path}?" + urllib.parse.urlencode({**params, "format": "json"}), timeout=40))
    return [r["data"] for r in d.get("data", [])]


def us_banks_5b(refresh: bool = False) -> list[dict]:
    """Active US banks with assets >= $5B (cached for 7 days): name, assets ($k), parent holding company, state."""
    if LIST_FILE.exists() and not refresh:
        cached = json.loads(LIST_FILE.read_text(encoding="utf-8"))
        if (dt.datetime.now() - dt.datetime.fromisoformat(cached["fetched"])).days < 7:
            return cached["banks"]
    rows = _fdic("institutions", {"filters": f"ACTIVE:1 AND ASSET:[{MIN_ASSETS_K} TO *]",
                                  "fields": "NAME,ASSET,NAMEHCR,STALP,CITY,CERT,REPDTE", "sort_by": "ASSET",
                                  "sort_order": "DESC", "limit": 1000})
    banks = [{"name": r["NAME"], "assets_k": r["ASSET"], "parent": (r.get("NAMEHCR") or "").strip(), "state": r.get("STALP"),
              "city": r.get("CITY"), "cert": r.get("CERT"), "as_of": r.get("REPDTE")} for r in rows]
    DATA.mkdir(exist_ok=True)
    LIST_FILE.write_text(json.dumps({"fetched": dt.datetime.now().isoformat(), "banks": banks}), encoding="utf-8")
    NAMES_FILE.write_text(json.dumps(match_names(banks)), encoding="utf-8")
    log(f"banks: {len(banks)} US banks >= $5B from FDIC")
    return banks


def match_names(banks: list[dict]) -> list[str]:
    """Names to spot these banks in headlines: the bank's own name without legal suffixes, skipping generic ones."""
    out = set()
    for b in banks:
        n = re.sub(r",?\s+(National Association|N\.A\.|Inc\.?|FSB|SSB|National Bank Association)$", "", b["name"], flags=re.I).strip()
        n = re.sub(r"\s+\(.*\)$", "", n)
        if len(n) >= 8 and len(n.split()) >= 2 and not _GENERIC.match(n):
            out.add(n)
    return sorted(out)


def failures(months: int = 36) -> list[dict]:
    """US bank failures in the last `months` (FDIC), newest first, with assets at failure."""
    since = (dt.date.today() - dt.timedelta(days=months * 31))
    rows = _fdic("failures", {"fields": "NAME,FAILDATE,QBFASSET,QBFDEP,CITYST,RESTYPE1,COST,CERT",
                              "sort_by": "FAILDATE", "sort_order": "DESC", "limit": 200})
    out = []
    for r in rows:
        try:
            d = dt.datetime.strptime(r["FAILDATE"], "%m/%d/%Y").date()
        except (KeyError, ValueError):
            continue
        if d >= since:
            out.append({"name": r["NAME"].title(), "date": d.isoformat(), "assets_k": r.get("QBFASSET"),
                        "deposits_k": r.get("QBFDEP"), "place": (r.get("CITYST") or "").title(),
                        "resolution": {"PA": "purchase & assumption", "PI": "purchase & assumption (insured deposits)",
                                       "PO": "payout"}.get(r.get("RESTYPE1"), r.get("RESTYPE1") or ""),
                        "cost_k": r.get("COST")})
    return out


def money(k) -> str:
    """$ thousands -> '$6.1B' / '$305M'."""
    if k in (None, ""):
        return "–"
    v = float(k) * 1000
    return f"${v / 1e12:.2f}T" if v >= 1e12 else f"${v / 1e9:.1f}B" if v >= 1e9 else f"${v / 1e6:.0f}M"


# ------------------------------------------------------------ G-SIBs (FSB)
def _parse_gsib_text(text: str) -> dict:
    """Bucket -> bank names from the FSB list PDF's annex table."""
    m = re.search(r"G-SIBs as of [A-Z][a-z]+ \d{4}", text)        # the annex table's heading
    i = m.start() if m else text.rfind("allocated to buckets")
    lines = [l.strip() for l in text[i:].splitlines() if l.strip()]
    buckets, cur = {}, None
    for l in lines[1:]:
        if re.match(r"^\d{2}\s", l) or l.lower().startswith("compared with"):
            break
        if re.fullmatch(r"[1-5]", l):
            cur = l
            buckets[cur] = []
            continue
        if cur is None or re.fullmatch(r"\(\d\.\d%\)", l) or l.startswith("Bucket") or l == "(Empty)":
            continue
        buckets[cur].append(re.sub(r"\s{2,}", " ", l))
    return buckets


def gsib_list(refresh: bool = False) -> dict:
    """Latest FSB G-SIB list {"year", "published", "source", "buckets": {"5": [...], ...}, "changes"}; re-checked monthly."""
    cached = json.loads(GSIB_FILE.read_text(encoding="utf-8")) if GSIB_FILE.exists() else None
    if cached and not refresh and (dt.datetime.now() - dt.datetime.fromisoformat(cached["checked"])).days < 28:
        return cached
    try:
        from .sources import parse_feed
        import pypdf
        items = [a for a in parse_feed(http_get("https://www.fsb.org/feed/")) if re.search(r"G-SIB list", a["title"], re.I)]
        if not items:
            raise ValueError("no G-SIB release in the FSB feed")
        rel = http_get(items[0]["link"]).decode("utf-8", "replace")
        list_page = next((l for l in re.findall(r'href="([^"]+)"', rel) if "list-of-global-systemically-important-banks" in l), None)
        page = http_get(list_page).decode("utf-8", "replace") if list_page else rel
        pdf_url = re.findall(r'href="([^"]+\.pdf)"', page)[0]
        text = "\n".join(p.extract_text() for p in pypdf.PdfReader(io.BytesIO(http_get(pdf_url))).pages)
        buckets = _parse_gsib_text(text)
        n = sum(len(v) for v in buckets.values())
        if n < 20:
            raise ValueError(f"parsed only {n} banks")
        m = re.search(r"Compared with the list of G\s*-?\s*SIBs published in \d{4},(.+?)(?:\n\s*\n|\d{2}\s+The bucket)", text, re.S)
        year = re.search(r"(\d{4}) List of Global Systemically", text)
        data = {"year": year.group(1) if year else "", "published": items[0]["published"].date().isoformat() if items[0].get("published") else "",
                "source": pdf_url, "release": items[0]["link"], "buckets": buckets,
                "changes": re.sub(r"\s+", " ", m.group(1)).strip() if m else "", "checked": dt.datetime.now().isoformat()}
        if cached and cached.get("year") and cached["year"] != data["year"]:
            data["previous"] = {"year": cached["year"], "buckets": cached["buckets"]}
        elif cached and cached.get("previous"):
            data["previous"] = cached["previous"]
        GSIB_FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")
        log(f"banks: FSB G-SIB list {data['year']}: {n} banks")
        return data
    except Exception as e:  # noqa: BLE001
        log(f"banks: G-SIB list refresh failed ({e}); using cached copy")
        if cached:
            return cached
        raise


# ------------------------------------------------------------ ownership (Yahoo)
def holders(tickers: list[str]) -> dict:
    """ticker -> {"inst_pct", "insider_pct", "n_inst", "top": [(holder, pct, date)]} from Yahoo quoteSummary."""
    from .sources import _summary, _yahoo_session
    import concurrent.futures as cf
    op, crumb = _yahoo_session()

    def one(t):
        try:
            r = _summary(op, crumb, t, "majorHoldersBreakdown,institutionOwnership,fundOwnership")
            mh = r.get("majorHoldersBreakdown") or {}
            raw = lambda k: (mh.get(k) or {}).get("raw") if isinstance(mh.get(k), dict) else mh.get(k)
            g = lambda h, k: (h.get(k) or {}).get("raw") if isinstance(h.get(k), dict) else None
            ext = lambda lst: [[h["organization"], g(h, "pctHeld"), (h.get("reportDate") or {}).get("fmt"), g(h, "position"),
                                g(h, "value"), g(h, "pctChange")] for h in lst[:10]]
            inst = (r.get("institutionOwnership") or {}).get("ownershipList", [])
            top = [(h["organization"], g(h, "pctHeld"), (h.get("reportDate") or {}).get("fmt")) for h in inst[:6]]
            return t, {"inst_pct": raw("institutionsPercentHeld"), "insider_pct": raw("insidersPercentHeld"),
                       "n_inst": raw("institutionsCount"), "top": top, "top10": ext(inst),
                       "funds": ext((r.get("fundOwnership") or {}).get("ownershipList", [])), "v": 2}
        except Exception as e:  # noqa: BLE001
            return t, {"error": str(e)[:80]}

    with cf.ThreadPoolExecutor(4) as ex:
        out = dict(ex.map(one, tickers))
    failed = [t for t, v in out.items() if v.get("error")]
    if failed:                                   # Yahoo sessions sometimes fail in bursts: one slower retry with a new session
        op, crumb = _yahoo_session()
        out.update(dict(map(one, failed)))
        log(f"banks: holders retry {len(failed)} -> {sum(1 for t in failed if out[t].get('error'))} still failing")
    return out


# ------------------------------------------------------------ report pieces
def failures_html(rows: list[dict]) -> str:
    h = ["<h2>US bank failures (FDIC)</h2><p class=sub>Every FDIC-insured bank closed by regulators in the last 3 years, "
         "newest first, from the FDIC's failed-bank records. Assets and deposits at the last quarter before failure; cost = "
         "FDIC's estimated loss to the Deposit Insurance Fund.</p>"]
    if not rows:
        return h[0] + "<p class=sub>No failures in this window.</p>"
    h.append("<div class=tbl><table><tr><th class=n>Bank</th><th class=n>Where</th><th>Closed</th><th>Assets</th><th>Deposits</th>"
             "<th>Est. cost to FDIC</th><th class=n>How resolved</th></tr>")
    for r in rows:
        big = " style='font-weight:600'" if (r["assets_k"] or 0) >= MIN_ASSETS_K else ""
        h.append(f"<tr{big}><td class=n>{E(r['name'])}</td><td class=n>{E(r['place'])}</td><td>{E(r['date'])}</td>"
                 f"<td>{money(r['assets_k'])}</td><td>{money(r['deposits_k'])}</td><td>{money(r['cost_k'])}</td>"
                 f"<td class=n>{E(r['resolution'])}</td></tr>")
    return "".join(h) + "</table></div><p class=meta>Bold = $5B+ in assets.</p>"


def stress_html(metrics: list[dict]) -> tuple[list[dict], str]:
    """Tracked banks and money managers sorted by 1-month share-price change, worst first (ETFs excluded)."""
    rows = [m for m in metrics if "ETF" not in m["name"] and m.get("chg_1m") is not None]
    rows.sort(key=lambda m: m["chg_1m"])
    pct = lambda v: "–" if v is None else f"{v * 100:+.1f}%"
    h = ["<h2>Stress watch</h2><p class=sub>Tracked banks and money managers ranked by 1-month share-price change, "
         "worst first. A sharp fall, a big |z| (move vs normal volatility) or a deep drop from the 52-week high is where "
         "trouble usually shows up first in the market. A price signal, not proof of a problem.</p>",
         "<div class=tbl><table><tr><th class=n>Bank / manager</th><th>Period</th><th>1 month</th><th>YTD</th>"
         "<th>From 52w high</th><th>z</th></tr>"]
    for m in rows[:15]:
        flag = " style='color:var(--down,#b3261e);font-weight:600'" if (m["chg_1m"] <= -0.15 or abs(m.get("z") or 0) >= 2) else ""
        h.append(f"<tr{flag}><td class=n><b>{E(m['symbol'])}</b> {E(m['name'])}</td><td>{pct(m.get('chg_period'))}</td>"
                 f"<td>{pct(m['chg_1m'])}</td><td>{pct(m.get('chg_ytd'))}</td><td>{pct(m.get('pct_from_52w_high'))}</td>"
                 f"<td>{(m.get('z') or 0):.1f}</td></tr>")
    ctx = [{"symbol": m["symbol"], "name": m["name"], "chg_1m": round(m["chg_1m"] * 100, 1),
            "from_high": None if m.get("pct_from_52w_high") is None else round(m["pct_from_52w_high"] * 100, 1),
            "z": round(m.get("z") or 0, 2)} for m in rows[:15]]
    return ctx, "".join(h) + "</table></div>"


# ------------------------------------------------------------ Bank Ownership & Tiers report
US_TIERS = [
    ("Category I - US G-SIBs", "The eight US banks on the FSB's global list. Strictest Fed rules: G-SIB capital surcharge, "
     "full liquidity coverage, annual stress test, total loss-absorbing capacity (TLAC)."),
    ("Category II - $700B+", "Very large banks that are not G-SIBs (or $75B+ in cross-border activity). Full liquidity and "
     "capital rules, annual stress test."),
    ("Category III - $250B to $700B", "Large banks (or $75B+ in certain risk measures). Annual stress test, reduced "
     "liquidity rules."),
    ("Category IV - $100B to $250B", "Stress test every other year; lightest of the enhanced rules."),
    ("Large regional - $10B to $100B", "Outside the Fed's enhanced categories. Supervised by the CFPB for consumer law from "
     "$10B; company-run stress tests no longer required."),
    ("Mid-size - $5B to $10B", "Regional and community lenders; the bottom of this report's $5B coverage line."),
]


def _us_parent_tiers(banks: list[dict]) -> list[tuple[str, list[dict]]]:
    """Group FDIC banks by parent holding company (bank-level assets summed) and place each parent in a US tier."""
    parents: dict = {}
    for b in banks:
        p = b["parent"] or b["name"]
        e = parents.setdefault(p, {"parent": p, "assets_k": 0, "banks": []})
        e["assets_k"] += b["assets_k"] or 0
        e["banks"].append(b)
    tiers = {t[0]: [] for t in US_TIERS}
    for e in sorted(parents.values(), key=lambda x: -x["assets_k"]):
        up = e["parent"].upper()
        gsib = next((v for k, v in US_GSIB_PARENTS.items() if k in up), None)
        a = e["assets_k"] * 1000
        if gsib:
            e["gsib"] = gsib
            t = US_TIERS[0][0]
        elif a >= 700e9:
            t = US_TIERS[1][0]
        elif a >= 250e9:
            t = US_TIERS[2][0]
        elif a >= 100e9:
            t = US_TIERS[3][0]
        elif a >= 10e9:
            t = US_TIERS[4][0]
        else:
            t = US_TIERS[5][0]
        tiers[t].append(e)
    return [(t, tiers[t]) for t, _ in US_TIERS]


EU_TIERS = [
    ("Global: G-SIBs (FSB)", "The world's most systemically important banks, listed by the Financial Stability Board each "
     "November in buckets 1-5. Higher bucket = bigger extra capital buffer (1.0% to 3.5% of risk-weighted assets) plus TLAC "
     "and resolvability requirements."),
    ("Europe: O-SIIs (other systemically important institutions)", "Each EU country's national authority names its "
     "domestically important banks every year (EBA guidelines) and sets an extra buffer for them. All European G-SIBs are "
     "O-SIIs too."),
    ("Euro area: ECB significant institutions", "Banks the ECB supervises directly (Single Supervisory Mechanism): total "
     "assets above EUR 30 billion, or economically important for their country, or large cross-border activity, or that "
     "received European rescue funding, plus the three largest banks in every member country (about 110 groups)."),
    ("Euro area: less significant institutions", "All other euro-area banks, supervised by national authorities with ECB "
     "oversight."),
    ("UK", "The Bank of England's Prudential Regulation Authority sets buffers for UK systemic banks; UK ring-fencing "
     "separates retail banking from investment banking at groups above the legal core-deposit threshold."),
    ("Switzerland", "FINMA designates systemically important banks (UBS, Zurich Cantonal Bank, Raiffeisen, PostFinance) "
     "under the Swiss 'too big to fail' rules."),
]


def tiers_report(cfg: dict, quotes_metrics: dict | None = None) -> tuple[str, dict]:
    """HTML body (no page chrome) + summary dict for the Bank Ownership & Tiers report."""
    gs = gsib_list()
    banks = us_banks_5b()
    listed = {s: n for t in cfg["themes"] if t["id"] == "banks" for g in t["groups"] for s, n in g["symbols"].items()
              if "ETF" not in n and "." not in s}
    own = holders(sorted(listed))
    b = []
    # 1 global
    b.append(f"<h2>1. Global tier: G-SIBs ({E(gs.get('year', ''))} FSB list)</h2><p class=sub>Published {E(gs.get('published', ''))} "
             f"by the Financial Stability Board. <a href='{E(gs.get('source', ''))}' target=_blank rel=noopener>Official list (PDF)</a>. "
             "Buffers apply from January fourteen months later. Next list: November.</p>")
    if gs.get("changes"):
        b.append(f"<p><b>Changes vs last year:</b> {E(gs['changes'])}</p>")
    b.append("<div class=tbl><table><tr><th>Bucket</th><th>Extra capital buffer</th><th class=n>Banks</th></tr>")
    for k, pct in (("5", "3.5%"), ("4", "2.5%"), ("3", "2.0%"), ("2", "1.5%"), ("1", "1.0%")):
        names = gs["buckets"].get(k) or []
        b.append(f"<tr><td>{k}</td><td>{pct}</td><td class=n>{E(', '.join(names)) if names else '(empty)'}</td></tr>")
    b.append("</table></div>")
    # 2 Europe and other systems
    b.append("<h2>2. The tier system, Europe to the US</h2><p class=sub>How banks are ranked for supervision outside the US. "
             "Definitions from the FSB, EBA, ECB, Bank of England and FINMA rulebooks.</p><ul class=plain>")
    b += [f"<li><b>{E(t)}</b> - {E(d)}</li>" for t, d in EU_TIERS]
    b.append("</ul>")
    # 3 US tiers with every $5B+ bank
    tiers = _us_parent_tiers(banks)
    as_of = banks[0]["as_of"] if banks else ""
    b.append(f"<h2>3. US tiers: every bank with $5B+ in assets</h2><p class=sub>{len(banks)} FDIC-insured banks, grouped by the "
             f"company that owns them, as of the {E(as_of)} call reports. Fed categories (2019 tailoring rule) are assigned by "
             "the size of the owner's US bank subsidiaries only, so a parent can sit a tier higher once its non-bank assets or "
             "cross-border activity are counted. Bank-level assets, not holding-company totals.</p>")
    summary = {"gsib_year": gs.get("year"), "us_banks": len(banks), "tiers": {}}
    for (t, desc), (_, rows) in zip(US_TIERS, tiers):
        summary["tiers"][t] = len(rows)
        b.append(f"<h3>{E(t)} <span class=sub>({len(rows)} owners)</span></h3><p class=sub>{E(desc)}</p>")
        if not rows:
            continue
        b.append("<div class=tbl><table><tr><th class=n>Owner (holding company)</th><th>US bank assets</th><th class=n>Banks it owns</th></tr>")
        for e in rows:
            subs = ", ".join(f"{x['name']} ({x['state']}, {money(x['assets_k'])})" for x in e["banks"])
            b.append(f"<tr><td class=n><b>{E(e['parent'].title())}</b>{(' · G-SIB' if e.get('gsib') else '')}</td>"
                     f"<td>{money(e['assets_k'])}</td><td class=n>{E(subs)}</td></tr>")
        b.append("</table></div>")
    # 4 who owns the listed banks
    b.append("<h2>4. Who owns the banks: largest shareholders</h2><p class=sub>For each tracked listed bank and money manager: "
             "share held by institutions and insiders and the six largest institutional holders (latest 13F / filings via "
             "Yahoo Finance). For foreign banks listed in the US this covers the US-traded shares (ADRs) only; home-market "
             "owners such as governments and sovereign funds are not included.</p>")
    b.append("<div class=tbl><table><tr><th class=n>Company</th><th>Institutions</th><th>Insiders</th><th>Holders</th>"
             "<th class=n>Largest institutional holders (% of shares)</th></tr>")
    common: dict = {}
    for s in sorted(own, key=lambda x: listed.get(x, x)):
        o = own[s]
        if o.get("error"):
            continue
        top = "; ".join(f"{h} {p * 100:.1f}%" for h, p, _ in o["top"] if p is not None)
        for h, p, _ in o["top"]:
            common[h] = common.get(h, 0) + 1
        f = lambda v: "–" if v is None else f"{v * 100:.1f}%"
        b.append(f"<tr><td class=n><b>{E(s)}</b> {E(listed.get(s, ''))}</td><td>{f(o['inst_pct'])}</td><td>{f(o['insider_pct'])}</td>"
                 f"<td>{o['n_inst'] or '–'}</td><td class=n>{E(top)}</td></tr>")
    b.append("</table></div>")
    top_common = sorted(common.items(), key=lambda x: -x[1])[:6]
    if top_common:
        b.append("<p><b>Who shows up most:</b> " + E(", ".join(f"{h} (top-6 holder in {n} of {len(own)})" for h, n in top_common))
                 + ". Index-fund managers hold large stakes in nearly every listed bank, so they own a slice of the system "
                 "rather than controlling any one bank.</p>")
    summary["common_holders"] = top_common
    return "".join(b), summary


def write_tiers_report(cfg: dict) -> tuple:
    """Writes reports/<date>-bank-tiers.html; returns (path, title)."""
    from .render import CSS
    run_at = dt.datetime.now()
    body, summary = tiers_report(cfg)
    title = f"Bank Ownership & Tiers - {run_at:%B %Y}"
    html = (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{E(title)}</title><style>{CSS}</style></head><body><main><h1>{E(title)}</h1>"
            f"<p class=sub>Who owns the banks and how they are tiered, from the global G-SIB list through Europe to every US "
            f"bank with $5B+ in assets. Updated {run_at:%b %d, %Y %I:%M %p}. Reference report; bank news is in the "
            f"Bank Collapses & Breaches section.</p>{body}</main></body></html>")
    out = REPORTS / f"{run_at:%Y-%m-%d}-bank-tiers.html"
    out.write_text(html, encoding="utf-8")
    (REPORTS / "latest-bank-tiers.html").write_text(html, encoding="utf-8")
    log(f"banks: tiers report -> {out} {summary['tiers']}")
    return out, title
