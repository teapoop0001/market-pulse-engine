"""Bank money tracker for the Banks section: balance sheet items (BSI), money moves, and what the big banks are buying.

Sources (official or straight from filings, no keys):
  Fed H.8 via FRED      weekly balance sheet of all US commercial banks: credit, loans by type, securities bought,
                        deposits at large vs small banks, cash (fred.stlouisfed.org/graph/fredgraph.csv)
  Fed H.4.1 via FRED    the Fed's own balance sheet, bank reserves, emergency lending, Treasury cash account;
                        overnight reverse repo; SOFR; money-market fund assets (Fed Z.1, quarterly)
  ECB BSI               euro-area bank balance sheet items: M1/M3 money growth, loans to firms and households, banks'
                        government-bond holdings (data-api.ecb.europa.eu, dataset BSI)
  13F filings           quarterly US equity holdings of the biggest banks and money managers, as filed with the SEC,
                        read from 13f.info's per-filing data (the SEC archive itself requires a contact e-mail)

Cached in data/bankmoney.json: series re-pulled every 6 hours (H.8 and H.4.1 are weekly), 13F every 7 days (quarterly).
"""
import csv
import datetime as dt
import io
import json
import re
import time
import concurrent.futures as cf

from . import DATA
from .render import E
from .util import curl_get, http_get, log

CACHE = DATA / "bankmoney.json"
F13_DIR = DATA / "13f"
SERIES_TTL_H = 6
UA_DATA = "MarketPulse/2.0 (personal research)"   # FRED stalls browser-like agents
F13_TTL_D = 7

B, M = 1e9, 1e6
# id, source, group, label, scale to dollars (None = a rate in %), what it tells you
SERIES = [
    # --- BSI: the US banking system's balance sheet (Fed H.8, all commercial banks, seasonally adjusted, weekly)
    ("TOTBKCR", "fred", "bsi", "Bank credit (loans + securities)", B, "Everything banks have lent or invested."),
    ("TOTLL", "fred", "bsi", "Loans and leases", B, "Credit going to the real economy."),
    ("DPSACBW027SBOG", "fred", "bsi", "Deposits", B, "Money customers keep at banks. Sharp falls = deposit flight."),
    ("CASACBW027SBOG", "fred", "bsi", "Cash assets", B, "Cash and reserves on hand: banks' liquidity cushion."),
    ("LTDACBW027SBOG", "fred", "bsi", "Large time deposits ($100k+ CDs)", B, "Rate-sensitive, 'hot' money banks pay up to keep."),
    # --- what banks are buying (H.8)
    ("TASACBW027SBOG", "fred", "buying", "Treasury & agency securities", B, "Government and agency bonds banks hold."),
    ("TNMACBW027SBOG", "fred", "buying", "Treasuries & agency debt (non-MBS)", B, "Plain government and agency bonds."),
    ("TMBACBW027SBOG", "fred", "buying", "Agency mortgage-backed securities", B, "Government-backed mortgage bonds."),
    ("TOTCI", "fred", "buying", "Business (C&I) loans", B, "Lending to companies."),
    ("RELACBW027SBOG", "fred", "buying", "Real estate loans", B, "Mortgages and commercial real estate lending."),
    ("CLSACBW027SBOG", "fred", "buying", "Consumer loans", B, "Credit cards, auto and other consumer credit."),
    # --- money moves
    ("DPSLCBW027SBOG", "fred", "moves", "Deposits at large banks", B, "Top 25 domestic banks."),
    ("DPSSCBW027SBOG", "fred", "moves", "Deposits at small banks", B, "All other domestic banks. Falling while large banks gain = flight to safety."),
    ("WRESBAL", "fred", "moves", "Bank reserves at the Fed", M, "Banks' cash parked at the Fed (weekly average)."),
    ("RRPONTSYD", "fred", "moves", "Fed overnight reverse repo", B, "Cash money funds park at the Fed overnight."),
    ("WTREGEN", "fred", "moves", "Treasury cash account (TGA)", M, "Government cash at the Fed. Rising TGA drains bank reserves."),
    ("WLCFLL", "fred", "moves", "Fed emergency & liquidity lending", M, "Discount window and facility loans. A jump = banks needing cash."),
    ("MMMFFAQ027S", "fred", "moves", "Money market fund assets", M, "Cash investors hold outside banks (quarterly)."),
    ("SOFR", "fred", "moves", "SOFR overnight rate", None, "What overnight secured cash costs. Spikes = funding strain."),
    # --- the Fed's balance sheet (H.4.1)
    ("WALCL", "fred", "fed", "Fed total assets", M, "Shrinking = quantitative tightening (QT)."),
    ("TREAST", "fred", "fed", "Fed Treasury holdings", M, "Treasuries the Fed owns outright."),
    ("WSHOMCB", "fred", "fed", "Fed mortgage-backed holdings", M, "MBS the Fed owns outright."),
    # --- ECB BSI: euro-area bank balance sheet items (monthly)
    ("M.U2.Y.V.M30.X.I.U2.2300.Z01.A", "ecb", "euro", "Euro-area M3 money, yearly growth", None, "Broad money supply."),
    ("M.U2.Y.V.M10.X.I.U2.2300.Z01.A", "ecb", "euro", "Euro-area M1 money, yearly growth", None, "Cash and overnight deposits."),
    ("M.U2.Y.U.A20T.A.I.U2.2240.Z01.A", "ecb", "euro", "Bank loans to euro-area firms, yearly growth", None, "Adjusted loans to non-financial corporations."),
    ("M.U2.Y.U.A20T.A.I.U2.2250.Z01.A", "ecb", "euro", "Bank loans to euro-area households, yearly growth", None, "Adjusted loans to households."),
    ("M.U2.N.A.A30.A.1.U2.2100.Z01.E", "ecb", "euro", "Euro-area banks' government bonds held", M, "Euro-area government debt held by banks (EUR)."),
]
GROUPS = [("bsi", "Bank balance sheets (BSI) · US", "Fed H.8, all US commercial banks, weekly"),
          ("buying", "What banks are buying", "Where US banks are putting money, Fed H.8 weekly"),
          ("moves", "Money moves", "Deposits shifting, cash at the Fed, emergency lending, money funds"),
          ("fed", "The Fed's balance sheet", "Fed H.4.1, weekly"),
          ("euro", "Bank balance sheets (BSI) · Euro area", "ECB BSI statistics, monthly")]

# 13F filers: biggest US banks plus the largest money managers. slug = 13f.info manager page.
MANAGERS = [("JPMorgan Chase", "JPM", "0000019617-jpmorgan-chase-co"),
            ("Bank of America", "BAC", "0000070858-bank-of-america-corp-de"),
            ("Citigroup", "C", "0000831001-citigroup-inc"),
            ("Wells Fargo", "WFC", "0000072971-wells-fargo-company-mn"),
            ("Goldman Sachs", "GS", "0000886982-goldman-sachs-group-inc"),
            ("Morgan Stanley", "MS", "0000895421-morgan-stanley"),
            ("BNY", "BK", "0001390777-bank-of-new-york-mellon-corp"),
            ("State Street", "STT", "0000093751-state-street-corp"),
            ("U.S. Bancorp", "USB", "0000036104-us-bancorp-de"),
            ("PNC", "PNC", "0000713676-pnc-financial-services-group-inc"),
            ("BlackRock", "BLK", "0002012383-blackrock-inc"),
            ("Berkshire Hathaway", "BRK", "0001067983-berkshire-hathaway-inc")]
F13 = "https://13f.info"


# ------------------------------------------------------------ series
def _fred(sid: str) -> list[tuple[str, float]]:
    since = (dt.date.today() - dt.timedelta(days=800)).isoformat()
    raw = curl_get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={since}", timeout=40, ua=UA_DATA).decode()   # FRED stalls on urllib
    out = []
    for row in list(csv.reader(io.StringIO(raw)))[1:]:
        if len(row) >= 2 and row[1] not in ("", "."):
            out.append((row[0], float(row[1])))
    return out


def _ecb(key: str) -> list[tuple[str, float]]:
    raw = http_get(f"https://data-api.ecb.europa.eu/service/data/BSI/{key}?format=csvdata&lastNObservations=30",
                   timeout=40, ua=UA_DATA).decode("utf-8", "replace")
    return [(r["TIME_PERIOD"] + "-01", float(r["OBS_VALUE"])) for r in csv.DictReader(io.StringIO(raw)) if r.get("OBS_VALUE")]


def _at_or_before(obs, day: str):
    v = [o for o in obs if o[0] <= day]
    return v[-1] if v else None


def _summarise(spec, obs) -> dict:
    sid, src, group, label, scale, why = spec
    d, v = obs[-1]
    last = dt.date.fromisoformat(d)
    gaps = [(dt.date.fromisoformat(b[0]) - dt.date.fromisoformat(a[0])).days for a, b in zip(obs[-6:], obs[-5:])]
    step = sorted(gaps)[len(gaps) // 2] if gaps else 7
    freq = "day" if step <= 3 else "week" if step <= 10 else "month" if step <= 40 else "quarter"
    rate = scale is None

    def chg(o):
        if not o:
            return None
        return round(v - o[1], 3) if rate else round((v - o[1]) * scale)

    def pct(o):
        return None if rate or not o or not o[1] else round((v / o[1] - 1) * 100, 2)

    prev = obs[-2] if len(obs) > 1 else None
    m1 = _at_or_before(obs, (last - dt.timedelta(days=28)).isoformat()) if freq in ("day", "week") else None
    y1 = _at_or_before(obs, (last - dt.timedelta(days=365)).isoformat())
    year = [o for o in obs if o[0] >= (last - dt.timedelta(days=365)).isoformat()]
    if len(year) > 60:                                        # daily series: thin to ~weekly points for the sparkline
        k = len(year) // 52 + 1
        year = year[::-1][::k][::-1]
    return {"id": sid, "src": src, "group": group, "label": label, "why": why, "date": d, "freq": freq, "rate": rate,
            "value": round(v, 3) if rate else round(v * scale), "cur": "EUR" if src == "ecb" and not rate else "USD",
            "chg": chg(prev), "chg_pct": pct(prev), "chg_1m": chg(m1), "chg_1m_pct": pct(m1),
            "chg_1y": chg(y1), "chg_1y_pct": pct(y1), "spark": [round(o[1], 3) for o in year]}


def series() -> list[dict]:
    def one(spec):
        for i in range(2):
            try:
                obs = _fred(spec[0]) if spec[1] == "fred" else _ecb(spec[0])
                return _summarise(spec, obs) if len(obs) >= 2 else None
            except Exception as e:  # noqa: BLE001
                if i:
                    log(f"bankmoney: {spec[0]} failed: {e}")
                time.sleep(2)
        return None
    with cf.ThreadPoolExecutor(4) as ex:
        return [r for r in ex.map(one, SERIES) if r]


# ------------------------------------------------------------ 13F: what the big banks are buying
def _latest_two(slug: str) -> list[tuple[str, str]]:
    """[(accession, 'Q3 2026'), (accession, 'Q2 2026')] from the manager page's filings table (newest first)."""
    html = http_get(f"{F13}/manager/{slug}", timeout=40).decode("utf-8", "replace")
    table = html.split("have since been restated")[0]           # skip superseded originals listed below the table
    out, seen = [], set()
    for acc, q, y in re.findall(r'href="/13f/(\d{18})-[a-z0-9-]*?-q([1-4])-(\d{4})', table):
        key = f"Q{q} {y}"
        if key not in seen:
            seen.add(key)
            out.append((acc, key))
        if len(out) == 2:
            break
    return out


def _holdings(acc: str) -> dict:
    """ticker (or CUSIP) -> (ticker, name, value $, shares) for one filing, options excluded; cached on disk (filings don't change)."""
    F13_DIR.mkdir(parents=True, exist_ok=True)
    f = F13_DIR / f"{acc}.json"
    if f.exists():
        rows = json.loads(f.read_text(encoding="utf-8"))
    else:
        rows = json.loads(http_get(f"{F13}/data/13f/{acc}", timeout=90))["data"]
        f.write_text(json.dumps(rows), encoding="utf-8")
        time.sleep(1)
    out = {}
    for r in rows:   # [ticker, issuer, class, cusip, value ($000), % of portfolio, shares, put/call, ...]
        if r[7] or not r[6]:
            continue
        e = out.setdefault(r[0] or r[3], [r[0] or "", r[1], 0.0, 0.0])
        e[2] += (r[4] or 0) * 1000
        e[3] += r[6] or 0
    return out


SPLITS = (2, 3, 4, 5, 6, 8, 10, 15, 20, 25, 30, 40, 50)


def _corporate_actions(pairs: list[tuple[dict, dict]]) -> tuple[dict, set]:
    """Share changes every filer shares are corporate actions, not buying or selling.
    Split: the median filer's share count moved by a split ratio (within 6%) and the price moved the opposite way
    (the 13F quarter-end price is the same for every filer). Gone: 75%+ of last quarter's holders no longer hold it
    (buyout, merger, delisting)."""
    import statistics
    ratios, held, exited = {}, {}, {}
    for cur, prev in pairs:
        for k, v in prev.items():
            held[k] = held.get(k, 0) + 1
            c = cur.get(k)
            if not c:
                exited[k] = exited.get(k, 0) + 1
            elif v[3] and c[3]:
                ratios.setdefault(k, []).append((c[3] / v[3], (v[2] / v[3]) / (c[2] / c[3]) if c[2] else 0))
    factors = {}
    for k, rs in ratios.items():
        if len(rs) < 5:
            continue
        m = statistics.median(r for r, _ in rs)
        px = statistics.median(p for _, p in rs)
        for c in SPLITS:
            if abs(m / c - 1) <= 0.06 and px >= 1.3:
                factors[k] = c
            elif abs(m * c - 1) <= 0.06 and px and px <= 1 / 1.3:
                factors[k] = 1 / c
    gone = {k for k, n in held.items() if n >= 5 and exited.get(k, 0) / n >= 0.75}
    return factors, gone


def _compare(cur: dict, prev: dict, factors: dict, gone: set) -> dict:
    moves = []
    for key, (tk, name, val, sh) in cur.items():
        p = prev.get(key)
        psh = (p[3] * factors.get(key, 1.0)) if p else 0
        price = val / sh if sh else 0
        flow = (sh - psh) * price
        kind = "new" if not p else "add" if sh > psh else "cut" if sh < psh else "same"
        if kind != "same":
            moves.append({"tk": tk, "name": name.title(), "kind": kind, "flow": round(flow), "value": round(val),
                          "pct": None if not psh else round((sh / psh - 1) * 100, 1)})
    for key, (tk, name, val, sh) in prev.items():
        if key not in cur and key not in gone:
            moves.append({"tk": tk, "name": name.title(), "kind": "exit", "flow": -round(val), "value": 0, "pct": -100.0})
    buys = sorted([m for m in moves if m["flow"] > 0], key=lambda m: -m["flow"])
    sells = sorted([m for m in moves if m["flow"] < 0], key=lambda m: m["flow"])
    return {"buys": buys[:10], "sells": sells[:10], "n_new": sum(m["kind"] == "new" for m in moves),
            "n_exit": sum(m["kind"] == "exit" for m in moves), "all": moves}


def holdings_13f() -> dict:
    loaded = []
    for name, ticker, slug in MANAGERS:
        try:
            two = _latest_two(slug)
            if len(two) == 2:
                loaded.append((name, ticker, two, _holdings(two[0][0]), _holdings(two[1][0])))
        except Exception as e:  # noqa: BLE001
            log(f"bankmoney: 13F {name} failed: {e}")
    factors, gone = _corporate_actions([(c, p) for *_, c, p in loaded])
    names = {k: v[1].title() for *_, c, p in loaded for d in (p, c) for k, v in d.items()}
    managers, pool = [], {}
    for name, ticker, two, cur, prev in loaded:
        try:
            c = _compare(cur, prev, factors, gone)
            for m in c.pop("all"):
                if m["tk"] and abs(m["flow"]) >= 1e6:
                    e = pool.setdefault(m["tk"], {"tk": m["tk"], "name": m["name"], "flow": 0, "buyers": [], "sellers": []})
                    e["flow"] += m["flow"]
                    (e["buyers"] if m["flow"] > 0 else e["sellers"]).append(ticker)
            managers.append({"name": name, "ticker": ticker, "quarter": two[0][1], "vs": two[1][1],
                             "url": f"{F13}/13f/{two[0][0]}", "positions": len(cur),
                             "value": round(sum(v[2] for v in cur.values())),
                             "value_prev": round(sum(v[2] for v in prev.values())), **c})
        except Exception as e:  # noqa: BLE001
            log(f"bankmoney: 13F {name} failed: {e}")
    allm = sorted(pool.values(), key=lambda e: -e["flow"])
    crowd = lambda rows: [r for r in rows if len(r["buyers"] if r["flow"] > 0 else r["sellers"]) >= 3]
    quarter = max((m["quarter"] for m in managers), key=lambda q: (q[-4:], q[1]), default="")
    return {"quarter": quarter, "managers": managers,
            "splits": sorted(f"{k} {f:g}-for-1" if f >= 1 else f"{k} 1-for-{1 / f:g}" for k, f in factors.items()),
            "gone": sorted(f"{k} ({names.get(k, '')})" if k != names.get(k) else k for k in gone),
            "consensus_buys": crowd(allm)[:12], "consensus_sells": crowd(allm[::-1])[:12]}


# ------------------------------------------------------------ plain-English money moves
def fmt_money(v, cur="USD") -> str:
    if v is None:
        return "–"
    s = "-" if v < 0 else ""
    a = abs(v)
    sym = "€" if cur == "EUR" else "$"
    txt = f"{a / 1e12:.2f}T" if a >= 1e12 else f"{a / 1e9:.1f}B" if a >= 1e9 else f"{a / 1e6:.0f}M" if a >= 1e6 else f"{a:,.0f}"
    return f"{s}{sym}{txt}"


def _moves(rows: list[dict], f13: dict) -> list[dict]:
    """Short, number-led lines on where money is moving. tone: up / down / warn / info."""
    by = {r["id"]: r for r in rows}
    out = []
    say = lambda t, tone="info": out.append({"t": t, "tone": tone})
    wk = lambda r: dt.date.fromisoformat(r["date"]).strftime("%b %d")
    dep, lg, sm = by.get("DPSACBW027SBOG"), by.get("DPSLCBW027SBOG"), by.get("DPSSCBW027SBOG")
    if dep and dep["chg"] is not None:
        t = f"Deposits at US banks {'rose' if dep['chg'] >= 0 else 'fell'} {fmt_money(abs(dep['chg']))} in the week to {wk(dep)}"
        if lg and sm and lg["chg"] is not None and sm["chg"] is not None:
            t += f" (large domestic banks {fmt_money(lg['chg'])}, small domestic banks {fmt_money(sm['chg'])}; the rest is foreign banks' US branches)"
        say(t + ".", "up" if dep["chg"] >= 0 else "down")
        if lg and sm and (sm["chg_1m"] or 0) < 0 < (lg["chg_1m"] or 0):
            say(f"Money is moving from small banks to big ones: small banks lost {fmt_money(-sm['chg_1m'])} of deposits over "
                f"4 weeks while large banks gained {fmt_money(lg['chg_1m'])}. That shift is an early stress signal.", "warn")
    sec, ci, re_, cons = by.get("TASACBW027SBOG"), by.get("TOTCI"), by.get("RELACBW027SBOG"), by.get("CLSACBW027SBOG")
    if sec and sec["chg_1m"] is not None:
        say(f"Banks {'added' if sec['chg_1m'] >= 0 else 'sold down'} {fmt_money(abs(sec['chg_1m']))} of Treasury & agency "
            f"securities over 4 weeks ({fmt_money(sec['chg_1y'])} over a year).", "up" if sec["chg_1m"] >= 0 else "down")
    parts = [f"{n} {fmt_money(r['chg_1m'])}" for n, r in (("business", ci), ("real estate", re_), ("consumer", cons))
             if r and r["chg_1m"] is not None]
    if parts:
        say("Loan growth over 4 weeks: " + ", ".join(parts) + ".")
    fl = by.get("WLCFLL")
    if fl:
        tone = "warn" if fl["value"] >= 20e9 or (fl["chg"] or 0) >= 5e9 else "info"
        say(f"Fed emergency & liquidity lending: {fmt_money(fl['value'])} (week change {fmt_money(fl['chg'])}).", tone)
    res, rrp, tga = by.get("WRESBAL"), by.get("RRPONTSYD"), by.get("WTREGEN")
    if res and res["chg"] is not None:
        t = f"Bank reserves at the Fed: {fmt_money(res['value'])} ({fmt_money(res['chg'])} on the week)"
        if tga and tga["chg"] is not None:
            t += f"; Treasury cash account {fmt_money(tga['value'])} ({fmt_money(tga['chg'])})"
        if rrp:
            t += f"; reverse repo {fmt_money(rrp['value'])}"
        say(t + ".")
    fed = by.get("WALCL")
    if fed and fed["chg_1y"] is not None:
        y, m4 = fed["chg_1y"], fed["chg_1m"] or 0
        say(f"The Fed's balance sheet is {fmt_money(fed['value'])}: {'up' if y >= 0 else 'down'} {fmt_money(abs(y))} over a "
            f"year, {'up' if m4 >= 0 else 'down'} {fmt_money(abs(m4))} over 4 weeks"
            f"{' (shrinking: quantitative tightening)' if m4 < 0 else ''}.", "down" if m4 < 0 else "up")
    mmf = by.get("MMMFFAQ027S")
    if mmf and mmf["chg"] is not None:
        say(f"Money market funds hold {fmt_money(mmf['value'])} ({fmt_money(mmf['chg'])} last quarter, "
            f"{fmt_money(mmf['chg_1y'])} over a year).", "up" if mmf["chg"] >= 0 else "down")
    m3, nfc = by.get("M.U2.Y.V.M30.X.I.U2.2300.Z01.A"), by.get("M.U2.Y.U.A20T.A.I.U2.2240.Z01.A")
    if m3:
        t = f"Euro area: M3 money growing {m3['value']:.1f}% a year"
        if nfc:
            t += f", bank loans to firms {nfc['value']:.1f}%"
        say(t + f" ({dt.date.fromisoformat(m3['date']):%B} data).")
    cb = f13.get("consensus_buys") or []
    if cb:
        say(f"Most-bought by the big banks and money managers in {f13['quarter']} (13F): " +
            ", ".join(f"{c['tk']} ({len(c['buyers'])} buyers, {fmt_money(c['flow'])})" for c in cb[:5]) + ".")
    return out


# ------------------------------------------------------------ build / cache
def get(force: bool = False) -> dict:
    cached = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    now = dt.datetime.now()
    age = lambda k: (now - dt.datetime.fromisoformat(cached[k])).total_seconds() if cached.get(k) else 1e12
    changed = False
    if force or age("series_at") > SERIES_TTL_H * 3600:
        rows = series()
        if len(rows) >= len(SERIES) // 2:
            cached.update(series=rows, series_at=now.isoformat())
            changed = True
    if force or age("f13_at") > F13_TTL_D * 86400:
        f13 = holdings_13f()
        if f13["managers"]:
            cached.update(f13=f13, f13_at=now.isoformat())
            changed = True
    if changed:
        cached["moves"] = _moves(cached.get("series", []), cached.get("f13", {}))
        DATA.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(cached, default=str), encoding="utf-8")
        log(f"bankmoney: {len(cached.get('series', []))} series, {len(cached.get('f13', {}).get('managers', []))} 13F filers")
    return {"groups": [{"id": g, "label": l, "sub": s} for g, l, s in GROUPS], "series": cached.get("series", []),
            "moves": cached.get("moves", []), "f13": cached.get("f13", {}), "updated": cached.get("series_at")}


def brief_ctx(d: dict) -> dict:
    """Compact version for the Claude brief prompt."""
    keep = ("label", "date", "value", "chg", "chg_1m", "chg_1y", "rate", "cur")
    f13 = d.get("f13") or {}
    return {"moves": [m["t"] for m in d.get("moves", [])], "series": [{k: r[k] for k in keep} for r in d.get("series", [])],
            "f13_quarter": f13.get("quarter"),
            "f13_consensus_buys": [{k: c[k] for k in ("tk", "name", "flow", "buyers")} for c in f13.get("consensus_buys", [])[:8]],
            "f13_consensus_sells": [{k: c[k] for k in ("tk", "name", "flow", "sellers")} for c in f13.get("consensus_sells", [])[:8]],
            "f13_by_bank": [{"bank": m["name"], "top_buys": [b["tk"] or b["name"] for b in m["buys"][:5]],
                             "top_sells": [s["tk"] or s["name"] for s in m["sells"][:5]]} for m in f13.get("managers", [])]}


def _chg_txt(r, key):
    v = r.get(key)
    if v is None:
        return "–"
    return (f"{v:+.2f} pt" if r["rate"] else fmt_money(v, r["cur"]) if v < 0 else "+" + fmt_money(v, r["cur"]))


def html(d: dict) -> str:
    """Report section (HTML, no page chrome) for the Bank Collapses & Breaches daily and weekly reports."""
    if not d.get("series"):
        return ""
    h = ["<h2>Bank money tracker</h2><p class=sub>Balance sheet items (BSI), money moves and what the big banks are buying. "
         "Fed H.8 / H.4.1 via FRED, ECB BSI statistics, and 13F filings. Changes are vs the previous release, ~4 weeks and "
         "1 year earlier.</p><ul>"]
    h += [f"<li>{E(m['t'])}</li>" for m in d["moves"]]
    h.append("</ul>")
    for g in d["groups"]:
        rows = [r for r in d["series"] if r["group"] == g["id"]]
        if not rows:
            continue
        h.append(f"<h3>{E(g['label'])} <span class=sub>({E(g['sub'])})</span></h3><div class=tbl><table><tr><th class=n>Item</th>"
                 "<th>Latest</th><th>As of</th><th>Last change</th><th>~4 weeks</th><th>1 year</th></tr>")
        for r in rows:
            val = f"{r['value']:.2f}%" if r["rate"] else fmt_money(r["value"], r["cur"])
            h.append(f"<tr><td class=n>{E(r['label'])}</td><td>{val}</td><td>{E(r['date'])}</td><td>{_chg_txt(r, 'chg')}</td>"
                     f"<td>{_chg_txt(r, 'chg_1m')}</td><td>{_chg_txt(r, 'chg_1y')}</td></tr>")
        h.append("</table></div>")
    f13 = d.get("f13") or {}
    if f13.get("managers"):
        h.append(f"<h3>What the big banks are buying ({E(f13['quarter'])} 13F filings)</h3><p class=sub>US-listed stock and "
                 "ETF positions reported to the SEC each quarter (45-day lag), compared with the quarter before. Flow = change "
                 "in shares x quarter-end price. Bank 13Fs include client and trust accounts they manage, not only their own "
                 "bets.</p><div class=tbl><table><tr><th class=n>Filer</th><th>Portfolio</th><th class=n>Biggest buys</th>"
                 "<th class=n>Biggest sells</th></tr>")
        for m in f13["managers"]:
            fx = lambda xs: ", ".join(f"{x['tk'] or x['name']} {fmt_money(x['flow'])}" for x in xs[:5])
            h.append(f"<tr><td class=n><a href='{E(m['url'])}' target=_blank rel=noopener><b>{E(m['name'])}</b></a> "
                     f"{E(m['quarter'])}</td><td>{fmt_money(m['value'])}</td><td class=n>{E(fx(m['buys']))}</td>"
                     f"<td class=n>{E(fx(m['sells']))}</td></tr>")
        h.append("</table></div>")
        if f13.get("splits"):
            h.append(f"<p class=meta>Adjusted for splits: {E(', '.join(f13['splits']))}.</p>")
        if f13.get("gone"):
            more = f" and {len(f13['gone']) - 25} more" if len(f13["gone"]) > 25 else ""
            h.append(f"<p class=meta>Left every portfolio (buyout, merger or delisting), not counted as selling: "
                     f"{E(', '.join(f13['gone'][:25]))}{more}.</p>")
    return "".join(h)


if __name__ == "__main__":
    import sys
    out = get(force="--force" in sys.argv)
    for m in out["moves"]:
        print("-", m["t"])
