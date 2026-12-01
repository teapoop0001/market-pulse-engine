"""Politician trades for the Invest search: stock buys and sells by members of the US House and Senate, per ticker.

Members of Congress must report trades over $1,000 within 45 days (STOCK Act, 2012) as a value range, not an exact
amount. The official filings are the House Clerk's PTR PDFs (disclosures-clerk.house.gov) and the Senate's eFD system
(efdsearch.senate.gov). Capitol Trades reads those filings and publishes them as structured data; its data feed
(bff.capitoltrades.com/trades, public JSON, no login) is used here, gently, with an honest client name, and every trade
links back to the official filing it came from. (Found 2026-11-29: the old House/Senate Stock Watcher S3 files now
return 403; Quiver and Finnhub need API keys.)

Each run fetches newest-first pages of 100 until it reaches trades it already has; the first run backfills the full
history (~360 pages, ~10 minutes). Output: app/data/pol/<0-39>.json shards ("p:<TICKER>"), loaded by the app only when
a card's Politician trades section is opened, plus app/data/pol/top.json (the biggest trades of the last 90 days)."""
import datetime as dt
import json
import time

from . import DATA, ROOT
from .util import http_get, log

API = "https://bff.capitoltrades.com/trades"
UA = "MarketPulse/2.0 (personal research)"
CACHE = DATA / "congress"
OUT = ROOT / "app" / "data" / "pol"
SHARDS = 40
BIG = 100_000                      # a "big" trade: the reported range's midpoint is $100K or more

# Capitol Trades reports the midpoint of the STOCK Act range; map it back to the range as filed
RANGES = [(1_000, 15_000), (15_001, 50_000), (50_001, 100_000), (100_001, 250_000), (250_001, 500_000), (500_001, 1_000_000),
          (1_000_001, 5_000_000), (5_000_001, 25_000_000), (25_000_001, 50_000_000), (50_000_001, None)]


def shard_of(key: str) -> int:      # same hash as the app's shardOf()
    h = 0
    for i, ch in enumerate(key):
        h = (h + (i + 1) * ord(ch)) % 100003
    return h % SHARDS


def rng(v):
    for lo, hi in RANGES:
        if v is not None and (hi is None or v <= hi):
            return [lo, hi]
    return [None, None]


def opt(r) -> str:
    """'CALL', 'PUT' or 'OPTION' for an options trade, '' for shares (and for rows stored before asset types were kept)."""
    if len(r) < 19 or r[18] != "stock-options":
        return ""
    ins = (r[19] if len(r) > 19 else "").upper()
    return "CALL" if "CALL" in ins else "PUT" if "PUT" in ins else "OPTION"


# assets without a ticker (Capitol Trades asset types): shown in members' records and the latest filings, never as a stock
KINDS = {"municipal-security": "MUNI BOND", "government-bond": "GOV BOND", "corporate-bond": "CORP BOND", "other-investment-fund": "FUND",
         "hedge-pe-fund": "PRIVATE FUND", "private-fund": "PRIVATE FUND", "mutual-fund": "MUTUAL FUND", "etf": "FUND", "etn": "FUND",
         "stock": "STOCK", "stock-options": "OPTIONS", "cryptocurrency": "CRYPTO", "commodity": "COMMODITY", "real-estate": "REAL ESTATE",
         "non-public-stock": "PRIVATE STOCK", "annuity": "ANNUITY", "cash": "CASH", "certificate-of-deposit": "CD"}


def asset_kind(asset_type: str | None, issuer: str | None) -> str:
    if "TREASURY" in (issuer or "").upper():
        return "TREASURY"
    at = (asset_type or "").lower()
    return KINDS.get(at) or (at.replace("-", " ").upper()[:14] if at else "OTHER")


def notick(t: str) -> bool:
    return t.startswith("#")


def _row(d: dict) -> list | None:
    a, p, iss = d.get("asset") or {}, d.get("politician") or {}, d.get("issuer") or {}
    t = (a.get("assetTicker") or iss.get("issuerTicker") or "").split(":")[0].upper()
    if d.get("txType") not in ("buy", "sell", "exchange", "receive"):
        return None
    if not t:                       # no ticker: municipal bonds, Treasuries, private funds... kept as "#<KIND>" (member records only)
        t = "#" + asset_kind(a.get("assetType"), iss.get("issuerName"))
    name = ((p.get("nickname") or p.get("firstName") or "") + " " + (p.get("lastName") or "")).strip()
    return [d["_txId"], d.get("txDate"), d.get("filingDate"), t, d.get("txType"), d.get("value"), d.get("owner"),
            d.get("chamber") or p.get("chamber"), name, (p.get("party") or "")[:1].upper(), (p.get("_stateId") or "").upper(),
            d.get("filingURL"), iss.get("issuerName"), d.get("price"), d.get("size"), d.get("reportingGap"), d.get("committees") or [],
            d.get("_politicianId"), a.get("assetType") or "", a.get("instrument") or ""]


def fetch(max_pages: int = 400) -> int:
    """Newest-first pages until a page brings nothing new. Returns how many new trades were added."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "trades.json"
    have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    full = not have or (not (CACHE / "_notick_v1").exists() and max_pages >= 300)   # once: bonds/funds were dropped before
    reached_end = False
    new = 0
    for page in range(1, max_pages + 1):
        try:
            j = json.loads(http_get(f"{API}?pageSize=100&page={page}", timeout=60, ua=UA))
        except Exception as e:  # noqa: BLE001
            log(f"congress: page {page} failed: {e}")
            break
        rows = j.get("data") or []
        added = 0
        for d in rows:
            r = _row(d)
            if r and str(r[0]) not in have:
                have[str(r[0])] = r
                added += 1
        new += added
        total = ((j.get("meta") or {}).get("paging") or {}).get("totalPages") or 0
        if not rows or page >= total:
            reached_end = True
            break
        if added == 0 and not full:
            break
        if full and page % 50 == 0:
            f.write_text(json.dumps(have), encoding="utf-8")       # save progress during the first backfill
        time.sleep(1.5)
    if have and not (CACHE / "_types_v1").exists():
        try:
            for page in range(1, 20):
                j = json.loads(http_get(f"{API}?pageSize=100&page={page}&assetType=stock-options", timeout=60, ua=UA))
                for d in j.get("data") or []:
                    r = have.get(str(d.get("_txId")))
                    if r is not None:
                        a = d.get("asset") or {}
                        have[str(d["_txId"])] = r[:18] + [a.get("assetType") or "stock-options", a.get("instrument") or ""]
                if page >= ((j.get("meta") or {}).get("paging") or {}).get("totalPages", 0):
                    break
                time.sleep(1.5)
            (CACHE / "_types_v1").write_text("ok", encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            log(f"congress: option marking failed: {e}")
    f.write_text(json.dumps(have), encoding="utf-8")
    if full and reached_end:
        (CACHE / "_notick_v1").write_text("ok", encoding="utf-8")
    log(f"congress: {new} new trades, {len(have)} stored")
    return new


def build() -> int:
    """Per-ticker shards + the biggest recent trades. Returns the number of tickers with politician trades."""
    f = CACHE / "trades.json"
    if not f.exists():
        return 0
    every = sorted(json.loads(f.read_text(encoding="utf-8")).values(), key=lambda r: (r[1] or "", r[2] or ""), reverse=True)
    rows = [r for r in every if not notick(r[3])]      # stocks, funds with tickers, coins (ticker cards, rankings)
    today = dt.date.today()
    d90, d365 = (today - dt.timedelta(days=90)).isoformat(), (today - dt.timedelta(days=365)).isoformat()
    by: dict = {}
    for r in rows:
        by.setdefault(r[3], []).append(r)

    def slim0(r):    # [txDate, filed, member, party, state, chamber, type, lo, hi, owner, url, shares, price, days to report, politician id, option]
        lo, hi = rng(r[5])
        return [r[1], r[2], r[8], r[9], r[10], (r[7] or "")[:1].upper(), r[4], lo, hi, r[6], r[11], r[14], r[13], r[15], r[17], opt(r)]

    from . import congress_plus                     # + [stock % since, S&P 500 % since, committee overlap] (pulse/congress_plus.py)
    try:
        scorer, profiles = congress_plus.make_scorer(rows)
    except Exception as e:  # noqa: BLE001
        log(f"congress+: scorer failed: {e}"); scorer, profiles = None, {}

    def slim(r):
        return slim0(r) + (scorer.extras(r) if scorer else [None, None, ""])

    shards = [dict() for _ in range(SHARDS)]
    for t, rs in by.items():
        yr = [r for r in rs if (r[1] or "") >= d365]
        buys = [r for r in yr if r[4] == "buy"]
        sells = [r for r in yr if r[4] == "sell"]
        members: dict = {}
        for r in yr:
            m = members.setdefault(r[8], {"n": r[8], "p": r[9], "s": r[10], "c": (r[7] or "")[:1].upper(), "b": 0, "x": 0, "v": 0})
            m["b" if r[4] == "buy" else "x"] += 1
            m["v"] += (r[5] or 0) * (1 if r[4] == "buy" else -1)
        rec = {"t": t, "name": rs[0][12], "total": len(rs), "first": rs[-1][1],
               "y": {"buys": len(buys), "sells": len(sells), "buy_v": sum(r[5] or 0 for r in buys), "sell_v": sum(r[5] or 0 for r in sells),
                     "members": len(members), "big_buys": sum(1 for r in buys if (r[5] or 0) >= BIG), "big_sells": sum(1 for r in sells if (r[5] or 0) >= BIG)},
               "q": {"buys": sum(1 for r in rs if r[4] == "buy" and (r[1] or "") >= d90), "sells": sum(1 for r in rs if r[4] == "sell" and (r[1] or "") >= d90)},
               "big": [slim(r) for r in rs if (r[5] or 0) >= BIG][:15],
               "trades": [slim(r) for r in rs[:40]],
               "who": sorted(members.values(), key=lambda m: -(m["b"] + m["x"]))[:8],
               "fetched": today.isoformat()}
        shards[shard_of("p:" + t)]["p:" + t] = rec
    OUT.mkdir(parents=True, exist_ok=True)
    for i, s in enumerate(shards):
        (OUT / f"{i}.json").write_text(json.dumps(s, separators=(",", ":")), encoding="utf-8")
    recent = [r for r in rows if (r[1] or "") >= d90 and r[4] in ("buy", "sell")]
    top = {"buys": [[r[3]] + slim(r) for r in sorted((r for r in recent if r[4] == "buy"), key=lambda r: -(r[5] or 0))[:25]],
           "sells": [[r[3]] + slim(r) for r in sorted((r for r in recent if r[4] == "sell"), key=lambda r: -(r[5] or 0))[:25]],
           "fetched": today.isoformat()}
    (OUT / "top.json").write_text(json.dumps(top, separators=(",", ":")), encoding="utf-8")
    tracker(every, slim, today)
    if scorer:
        try:
            congress_plus.build(every, slim0, scorer, profiles, today)
        except Exception as e:  # noqa: BLE001
            log(f"congress+: member profiles failed: {e}")
    log(f"congress: shards for {len(by)} tickers")
    return len(by)


# Crypto: coins reported directly (Capitol Trades asset type "crypto", tickers like $BTC) and the stocks and funds whose
# price is crypto (spot bitcoin/ether ETFs, MicroStrategy, Coinbase, Robinhood, miners)
COIN_IDS = {"BTC": "bitcoin", "ETH": "ethereum", "LTC": "litecoin", "SOL": "solana", "XRP": "ripple", "SUI": "sui", "GRT": "the-graph",
            "AERO": "aerodrome-finance", "VIRTUAL": "virtual-protocol", "VELO": "velodrome-finance", "SKI": "ski-mask-dog", "DOGE": "dogecoin",
            "ADA": "cardano", "AVAX": "avalanche-2", "LINK": "chainlink", "DOT": "polkadot"}
CRYPTO_LINKED = {"IBIT", "FBTC", "GBTC", "BITB", "ARKB", "BITO", "HODL", "BTCO", "EZBC", "BRRR", "BTCW", "ETHA", "ETHE", "FETH", "ETHW",
                 "MSTR", "COIN", "HOOD", "MARA", "RIOT", "CLSK", "HUT", "BITF", "CIFR", "WULF", "IREN", "GLXY", "CRCL", "BLSH", "SQ", "XYZ"}


def tracker(rows: list, slim, today: dt.date) -> None:
    """app/data/pol/tracker.json for the Invest > Politicians page: the latest filings, the biggest trades, what Congress
    is buying and selling most, crypto trades, and the most active members."""
    d30, d90, d365 = ((today - dt.timedelta(days=n)).isoformat() for n in (30, 90, 365))

    def row(r):      # [ticker, issuer, coin id or "", crypto kind (2 coin, 1 crypto stock/fund, 0 other)] + slim
        t = r[3]
        coin = t[1:] if t.startswith("$") else ""
        return [coin or t, r[12] or "", COIN_IDS.get(coin, "") if coin else "", 2 if coin else 1 if t in CRYPTO_LINKED else 0] + slim(r)

    alls = [r for r in rows if r[4] in ("buy", "sell")]            # everything filed, bonds and funds too
    bs = [r for r in alls if not notick(r[3])]
    latest = sorted(alls, key=lambda r: (r[2] or "", r[1] or ""), reverse=True)[:120]

    def most(kind):
        agg: dict = {}
        for r in bs:
            if r[4] != kind or (r[1] or "") < d90:
                continue
            a = agg.setdefault(r[3], {"t": r[3][1:] if r[3].startswith("$") else r[3], "n": r[12] or "", "k": 0, "v": 0, "m": set(), "last": ""})
            a["k"] += 1
            a["v"] += r[5] or 0
            a["m"].add(r[8])
            a["last"] = max(a["last"], r[1] or "")
        out = sorted(agg.values(), key=lambda a: (-len(a["m"]), -a["k"], -a["v"]))[:20]
        return [[a["t"], a["n"], a["k"], len(a["m"]), a["v"], a["last"], sorted(a["m"])[:4]] for a in out]

    crypto_rows = [r for r in bs if r[3].startswith("$") or r[3] in CRYPTO_LINKED]
    mem: dict = {}
    for r in alls:
        if (r[1] or "") < d90:
            continue
        m = mem.setdefault(r[8], {"n": r[8], "p": r[9], "s": r[10], "c": (r[7] or "")[:1].upper(), "b": 0, "x": 0, "v": 0, "t": {}, "last": ""})
        m["b" if r[4] == "buy" else "x"] += 1
        m["v"] += r[5] or 0
        t = r[3][1:] if r[3].startswith("$") else r[3]
        if not notick(t):
            m["t"][t] = m["t"].get(t, 0) + 1
        m["last"] = max(m["last"], r[2] or "")
    members = sorted(mem.values(), key=lambda m: -(m["b"] + m["x"]))[:20]
    for m in members:
        m["t"] = [k for k, _ in sorted(m["t"].items(), key=lambda kv: -kv[1])[:5]]
    r30 = [r for r in alls if (r[1] or "") >= d30]
    out = {"latest": [row(r) for r in latest],
           "big_buys": [row(r) for r in sorted((r for r in alls if r[4] == "buy" and (r[1] or "") >= d90), key=lambda r: -(r[5] or 0))[:25]],
           "big_sells": [row(r) for r in sorted((r for r in alls if r[4] == "sell" and (r[1] or "") >= d90), key=lambda r: -(r[5] or 0))[:25]],
           "most_bought": most("buy"), "most_sold": most("sell"),
           "crypto": [row(r) for r in sorted(crypto_rows, key=lambda r: (r[1] or ""), reverse=True) if (r[1] or "") >= d365 or r[3].startswith("$")][:80],
           "crypto_n": {"coins": sum(1 for r in crypto_rows if r[3].startswith("$")), "linked_365": sum(1 for r in crypto_rows if not r[3].startswith("$") and (r[1] or "") >= d365)},
           "members": members,
           "n30": {"trades": len(r30), "buys": sum(1 for r in r30 if r[4] == "buy"), "sells": sum(1 for r in r30 if r[4] == "sell"),
                   "members": len({r[8] for r in r30}), "buy_v": sum(r[5] or 0 for r in r30 if r[4] == "buy"), "sell_v": sum(r[5] or 0 for r in r30 if r[4] == "sell")},
           "last_filed": max((r[2] or "") for r in rows) if rows else "", "total": len(rows), "fetched": today.isoformat()}
    (OUT / "tracker.json").write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")


def run(max_pages: int = 400) -> int:
    try:
        fetch(max_pages)
    except Exception as e:  # noqa: BLE001
        log(f"congress: fetch failed: {e}")
    return build()


if __name__ == "__main__":
    print(run())
