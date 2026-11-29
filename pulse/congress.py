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


def _row(d: dict) -> list | None:
    a, p, iss = d.get("asset") or {}, d.get("politician") or {}, d.get("issuer") or {}
    t = (a.get("assetTicker") or iss.get("issuerTicker") or "").split(":")[0].upper()
    if not t or d.get("txType") not in ("buy", "sell", "exchange", "receive"):
        return None
    name = ((p.get("nickname") or p.get("firstName") or "") + " " + (p.get("lastName") or "")).strip()
    return [d["_txId"], d.get("txDate"), d.get("filingDate"), t, d.get("txType"), d.get("value"), d.get("owner"),
            d.get("chamber") or p.get("chamber"), name, (p.get("party") or "")[:1].upper(), (p.get("_stateId") or "").upper(),
            d.get("filingURL"), iss.get("issuerName"), d.get("price"), d.get("size"), d.get("reportingGap"), d.get("committees") or [],
            d.get("_politicianId")]


def fetch(max_pages: int = 400) -> int:
    """Newest-first pages until a page brings nothing new. Returns how many new trades were added."""
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "trades.json"
    have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    full = not have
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
        if not rows or page >= total or (added == 0 and not full):
            break
        if full and page % 50 == 0:
            f.write_text(json.dumps(have), encoding="utf-8")       # save progress during the first backfill
        time.sleep(1.5)
    f.write_text(json.dumps(have), encoding="utf-8")
    log(f"congress: {new} new trades, {len(have)} stored")
    return new


def build() -> int:
    """Per-ticker shards + the biggest recent trades. Returns the number of tickers with politician trades."""
    f = CACHE / "trades.json"
    if not f.exists():
        return 0
    rows = sorted(json.loads(f.read_text(encoding="utf-8")).values(), key=lambda r: (r[1] or "", r[2] or ""), reverse=True)
    today = dt.date.today()
    d90, d365 = (today - dt.timedelta(days=90)).isoformat(), (today - dt.timedelta(days=365)).isoformat()
    by: dict = {}
    for r in rows:
        by.setdefault(r[3], []).append(r)

    def slim(r):     # [txDate, filed, member, party, state, chamber, type, lo, hi, owner, url, shares, price, days to report, politician id]
        lo, hi = rng(r[5])
        return [r[1], r[2], r[8], r[9], r[10], (r[7] or "")[:1].upper(), r[4], lo, hi, r[6], r[11], r[14], r[13], r[15], r[17]]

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
    log(f"congress: shards for {len(by)} tickers")
    return len(by)


def run(max_pages: int = 400) -> int:
    try:
        fetch(max_pages)
    except Exception as e:  # noqa: BLE001
        log(f"congress: fetch failed: {e}")
    return build()


if __name__ == "__main__":
    print(run())
