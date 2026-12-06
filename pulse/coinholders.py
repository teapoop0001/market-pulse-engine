"""Who holds a coin, for the Invest crypto cards:
  - public companies that hold it on their balance sheet (CoinGecko's free public-treasury list: Strategy, BitMine,
    Forward Industries...), with how many coins and the share of supply;
  - institutions that hold it through spot ETFs: the 13F holders of IBIT, FBTC, ETHA, BSOL... (pulse/holders2 records),
    added up across a coin's ETFs.
Refreshed about once a day (CoinGecko rate-limits hard: one coin every few seconds, the rest wait for the next run).
Output: app/data/coinhold.json, loaded by the app when a coin card's "Who holds it" is opened."""
import datetime as dt
import json
import time

from . import DATA, ROOT
from .util import http_get, log

OUT = ROOT / "app" / "data" / "coinhold.json"
CACHE = DATA / "coinhold.json"
TREASURY = ["bitcoin", "ethereum", "solana", "ripple", "binancecoin", "dogecoin", "litecoin", "avalanche-2", "chainlink", "sui",
            "hyperliquid", "tron", "the-open-network", "cardano", "polkadot", "near"]
ETFS = {   # spot ETFs (US) by coin: their 13F holders are institutions holding the coin through the fund
    "bitcoin": ["IBIT", "FBTC", "GBTC", "BTC", "ARKB", "BITB", "HODL", "BRRR", "EZBC", "BTCO", "BTCW"],
    "ethereum": ["ETHA", "FETH", "ETHE", "ETH", "ETHW", "CETH", "EZET", "QETH", "ETHV"],
    "solana": ["BSOL", "GSOL", "FSOL", "VSOL", "SOEZ", "SOLZ"],
    "ripple": ["XRPC", "GXRP", "XRPZ", "XRPR", "TOXR"],
    "dogecoin": ["GDOG", "TDOG", "DOJE"],
    "litecoin": ["LTCC"],
    "hedera-hashgraph": ["HBR"],
    "chainlink": ["GLNK"],
    "avalanche-2": ["AVAX"],
}


def etf_tickers() -> list[str]:
    return [t for L in ETFS.values() for t in L]


def _treasury(have: dict, budget_s: int = 90) -> None:
    end = time.time() + budget_s
    due = sorted(TREASURY, key=lambda c: (have.get(c) or {}).get("at", ""))
    for cid in due:
        rec = have.get(cid) or {}
        if rec.get("at", "") >= (dt.datetime.now() - dt.timedelta(hours=20)).isoformat() or time.time() > end:
            continue
        try:
            j = json.loads(http_get(f"https://api.coingecko.com/api/v3/companies/public_treasury/{cid}", timeout=40))
        except Exception as e:  # noqa: BLE001
            log(f"coinholders: {cid} treasury failed ({str(e)[:60]})"); time.sleep(8); continue
        if not isinstance(j, dict) or "companies" not in j:
            have[cid] = {"at": dt.datetime.now().isoformat(), "none": 1}; time.sleep(6); continue
        cos = sorted(j.get("companies") or [], key=lambda c: -(c.get("total_holdings") or 0))
        have[cid] = {"at": dt.datetime.now().isoformat(), "total": j.get("total_holdings"), "value": j.get("total_value_usd"),
                     "dom": j.get("market_cap_dominance"),
                     "cos": [[c.get("name"), (c.get("symbol") or "").replace(".US", ""), c.get("country"), c.get("total_holdings"),
                              c.get("total_current_value_usd"), c.get("percentage_of_total_supply")] for c in cos[:40]]}
        time.sleep(6)


def _etf_holders() -> dict:
    """{coin id: {"etfs": [tickers with data], "inst": [[holder, $ value, [etfs]], ...]}} from the deep holder records."""
    from .holders2 import CACHE as HC
    out = {}
    for cid, tickers in ETFS.items():
        agg, used = {}, []
        for t in tickers:
            f = HC / f"{t}.json"
            if not f.exists():
                continue
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                continue
            used.append(t)
            for h in rec.get("holders") or []:
                if not h.get("shares") or not h["shares"][0]:
                    continue
                a = agg.setdefault(h["name"], [h["name"], 0.0, []])
                a[1] += h.get("value") or 0
                a[2].append(t)
        if used:
            out[cid] = {"etfs": used, "q": (json.loads((HC / f"{used[0]}.json").read_text(encoding="utf-8")).get("quarters") or [""])[0],
                        "inst": [[a[0], round(a[1]), a[2]] for a in sorted(agg.values(), key=lambda a: -a[1])[:30]]}
    return out


def run(budget_s: int = 90) -> int:
    have = {}
    if CACHE.exists():
        try:
            have = json.loads(CACHE.read_text(encoding="utf-8"))
        except ValueError:
            have = {}
    _treasury(have, budget_s)
    CACHE.write_text(json.dumps(have), encoding="utf-8")
    etf = _etf_holders()
    coins = {}
    for cid in set(have) | set(etf):
        t = have.get(cid) or {}
        c = {}
        if t.get("cos"):
            c["tr"] = {k: t.get(k) for k in ("total", "value", "dom", "cos")}
        if cid in etf:
            c["etf"] = etf[cid]
        if c:
            coins[cid] = c
    OUT.write_text(json.dumps({"fetched": dt.date.today().isoformat(), "coins": coins}, separators=(",", ":")), encoding="utf-8")
    log(f"coinholders: {len(coins)} coins with holder data ({sum(1 for c in coins.values() if 'tr' in c)} treasury, {len(etf)} via ETFs)")
    return len(coins)


if __name__ == "__main__":
    print(run())
