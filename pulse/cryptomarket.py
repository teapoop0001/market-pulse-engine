"""Crypto section: the top coins by market cap and the name lists the news filter uses.

refresh() (at most every 6 hours, from collect) pulls CoinGecko's top 1,000 coins and writes
  data/crypto_top.json        the coin table for the app (top 500: rank, ticker, name, price, 24h, 7d, market cap)
  data/crypto_tier1_names.json  names + tickers of coins ranked 1-500: news about them always counts
  data/crypto_tier2_names.json  coins ranked 501-1,000: their news counts only when it's crucial (hack, delisting,
                                 lawsuit, depeg, collapse, ETF, big deal, big move); see Matcher "tier_gate"
Names that are ordinary English words (from the 10,000 most common English words, e.g. "Story", "Render", "Graph") are
left out, and tickers only match in capitals, so everyday text never looks like coin news; such coins still match through
the section's crypto words. Tokenized stocks, funds and treasuries in CoinGecko's ranking are left out of the lists.
"""
from __future__ import annotations

import json
import re
import time

from . import DATA
from .util import http_get, log

TOP = DATA / "crypto_top.json"
TIER1 = DATA / "crypto_tier1_names.json"
TIER2 = DATA / "crypto_tier2_names.json"
WORDS = DATA / "common_english_words.txt"
WORDS_URL = "https://raw.githubusercontent.com/first20hours/google-10000-english/master/google-10000-english-no-swears.txt"
MAX_AGE = 6 * 3600
# short uppercase strings that are everyday acronyms, never coin evidence on their own
# coin names that are also common names, products or places in other news (their tickers still count, in capitals)
AMBIGUOUS = {"stacks", "kite", "holo", "dolphin", "mantle", "jupiter", "tensor", "songbird", "apex", "verus", "eurite", "zest",
             "nexus", "orbit", "nova", "atlas", "titan", "phoenix", "zeus", "matrix", "vector", "quant", "sonic", "aura", "echo",
             "bitget", "ronin", "berachain"}
ACRONYMS = {"USD", "EUR", "CEO", "CFO", "CTO", "SEC", "ETF", "ETFS", "IPO", "FBI", "DOJ", "GDP", "CPI", "NFT", "NFTS", "API",
            "USA", "IRS", "FED", "ATH", "TVL", "DEX", "CEX", "KYC", "AML", "OTC", "AI", "AGI", "LLM", "GPU", "CPU", "APY", "APR",
            "DAO", "DAOS", "RWA", "OK", "TV", "UK", "EU", "UN", "NYSE", "FOMC", "PCE", "ECB", "BOJ", "PBOC", "IMF", "WEF", "USDC",
            "LAYER", "WAL", "ONE", "TWO", "TOP", "NEW", "BIG", "WIN", "HOT", "GAS", "MOVE", "SAFE", "ANY", "ALL", "IQ", "EGLD"}


def _common_words() -> set:
    if not WORDS.exists() or WORDS.stat().st_size < 1000:
        try:
            WORDS.write_bytes(http_get(WORDS_URL, timeout=30))
        except Exception as e:  # noqa: BLE001
            log(f"crypto: word list unavailable ({e}); using a short built-in list")
            return {"story", "render", "graph", "maker", "flow", "core", "beam", "stacks", "theta", "helium", "compound", "curve",
                    "near", "sky", "usual", "movement", "walrus", "pi", "sun", "kite", "pump", "jupiter", "celestia", "spark"}
    return {w.strip().lower() for w in WORDS.read_text(encoding="utf-8").splitlines() if w.strip()}


def _clean_name(n: str) -> str:
    n = re.sub(r"\s*\(.*?\)\s*", " ", n or "").strip()
    return re.sub(r"\s+", " ", n)


NOT_CRYPTO = re.compile(r"xstock|tokeni[sz]ed|\bfund\b|treasur|\bvault\b|t-bill|\bbill\b|\bbonds?\b|money market|\bETF\b|"
                        r"\bstock\b|\bshares?\b|overnight|duration|securities|\bnotes?\b|\bcredit\b|lender|\bCLO\b|warrants?|"
                        r"\bSSTN?\b|\bSSL\b|tradable", re.I)


def is_crypto(c: dict) -> bool:
    """False for tokenized stocks, funds, treasuries and vault receipts (they sit in CoinGecko's ranking too)."""
    return not NOT_CRYPTO.search(c.get("name") or "")


def _terms(coins: list[dict], common: set) -> tuple[list[str], list[str]]:
    """(distinctive names, tickers) for a list of coins. Tickers are matched case-sensitively."""
    out, tks = set(), set()
    for c in coins:
        if not is_crypto(c):
            continue
        name = _clean_name(c.get("name", ""))
        low = name.lower()
        words = low.split()
        if len(name) >= 4 and not all(w in common for w in words) and low not in AMBIGUOUS:   # no everyday words
            out.add(name)
        sym = (c.get("symbol") or "").upper()
        if 3 <= len(sym) <= 8 and sym.isalnum() and sym not in ACRONYMS and sym.lower() not in common:
            tks.add(sym)
    order = lambda s: (-len(s), s)  # noqa: E731
    return sorted(out, key=order), sorted(tks, key=order)


def refresh(force: bool = False) -> bool:
    """Update the top-coin files when older than 6 hours. Returns True when they were rewritten."""
    if not force and TOP.exists() and time.time() - TOP.stat().st_mtime < MAX_AGE:
        return False
    from .invest import _cg_pages
    coins = _cg_pages(pages=(1, 2, 3, 4))
    coins = [c for c in coins if c.get("market_cap_rank")]
    coins.sort(key=lambda c: c["market_cap_rank"])
    if len(coins) < 400:
        log(f"crypto: only {len(coins)} coins from CoinGecko; keeping the previous lists")
        return False
    common = _common_words()
    t1 = [c for c in coins if c["market_cap_rank"] <= 500]
    t2 = [c for c in coins if 500 < c["market_cap_rank"] <= 1000]
    n1, k1 = _terms(t1, common)
    n2, k2 = _terms(t2, common)
    n1_low = {x.lower() for x in n1}
    n2 = [x for x in n2 if x.lower() not in n1_low]                      # a name in both tiers counts as top 500
    k2 = [x for x in k2 if x not in set(k1)]
    TIER1.write_text(json.dumps({"names": n1, "tickers": k1}, ensure_ascii=False), encoding="utf-8")
    TIER2.write_text(json.dumps({"names": n2, "tickers": k2}, ensure_ascii=False), encoding="utf-8")
    rows = [[c["id"], (c.get("symbol") or "").upper(), c.get("name"), c["market_cap_rank"], c.get("current_price"),
             _r(c.get("price_change_percentage_24h_in_currency")), _r(c.get("price_change_percentage_7d_in_currency")),
             c.get("market_cap"), c.get("total_volume")] for c in t1]
    TOP.write_text(json.dumps({"updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "coins": rows},
                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"crypto: top {len(t1)} + next {len(t2)} coins; top 500: {len(n1)} names + {len(k1)} tickers; "
        f"rank 501-1,000: {len(n2)} names + {len(k2)} tickers")
    return True


def _r(v):
    return None if v is None else round(v, 2)


def top_rows(n: int = 500) -> list:
    try:
        return json.loads(TOP.read_text(encoding="utf-8"))["coins"][:n]
    except (OSError, ValueError, KeyError):
        return []


def brief_ctx(n: int = 40) -> dict:
    """Biggest coins and the biggest 24h / 7-day movers in the top 500, for the Claude brief."""
    rows = top_rows()
    keep = lambda r: {"rank": r[3], "sym": r[1], "name": r[2], "price": r[4], "d1": r[5], "d7": r[6], "mcap": r[7]}  # noqa: E731
    moved = [r for r in rows if r[6] is not None]
    return {"top_20": [keep(r) for r in rows[:20]],
            "biggest_7d_gainers": [keep(r) for r in sorted(moved, key=lambda r: -r[6])[:n // 4]],
            "biggest_7d_losers": [keep(r) for r in sorted(moved, key=lambda r: r[6])[:n // 4]]}
