"""Growth watchlist: ranks a section's stocks on growth signals from analyst data and price trend.

Not a recommendation engine. It sorts the tracked names by four measurable things and shows the numbers behind the
order, so you can see which companies are expected to grow fastest and where expectations are moving:

  forward revenue growth   next fiscal year's consensus revenue vs this year's            30%
  analyst target upside    mean price target vs current price (only with 3+ analysts)    25%
  estimate revisions       this year's EPS estimate now vs 90 days ago                    20%
  price trend              1-month change and distance from the 52-week high               15%
  recent revenue growth    trailing-12-month revenue growth                                10%

Each signal is turned into a 0-1 rank among the names that have it (missing = middle, 0.5), then weighted.
Flags call out what makes a name riskier: losses, thin analyst coverage, penny-stock prices.
"""
import datetime as dt
import json

from .render import E
from .sources import fetch_outlook

WEIGHTS = {"fwd_growth": 0.30, "upside": 0.25, "revisions": 0.20, "trend": 0.15, "ttm_growth": 0.10}


def _outlook(con, tickers: list[str]) -> dict:
    """Today's analyst data per ticker, cached in the outlook table (same table the company pages use)."""
    today = dt.date.today().isoformat()
    have = {r["ticker"]: json.loads(r["data"]) for r in con.execute("SELECT ticker, data FROM outlook WHERE date=?", (today,))}
    missing = [t for t in tickers if t not in have]
    if missing:
        for t, o in fetch_outlook(missing).items():
            if o and not o.get("error"):
                con.execute("INSERT OR REPLACE INTO outlook VALUES(?,?,?)", (t, today, json.dumps(o)))
                have[t] = o
        con.commit()
    return have


def _rank(vals: dict) -> dict:
    """0..1 percentile rank of each non-missing value (ties share the average rank)."""
    xs = sorted(v for v in vals.values() if v is not None)
    if len(xs) < 2:
        return {k: 0.5 for k in vals}
    out = {}
    for k, v in vals.items():
        if v is None:
            out[k] = 0.5
        else:
            lo = sum(1 for x in xs if x < v)
            eq = sum(1 for x in xs if x == v)
            out[k] = (lo + (eq - 1) / 2) / (len(xs) - 1)
    return out


def build(con, theme_out: dict, plans_open: list[dict] | None = None, top: int = 12, label: str = "magnet and rare-earth",
          skip_groups: tuple = ()) -> tuple[list[dict], str]:
    """skip_groups: group names left out of the ranking (e.g. big-tech names whose growth has little to do with the theme)."""
    metrics = {m["symbol"]: m for g in theme_out["groups_out"] if g["name"] not in skip_groups for m in g["metrics"]}
    syms = [s for s, m in metrics.items() if "ETF" not in m["name"]]
    o = _outlook(con, syms)
    catalysts: dict = {}
    for p in plans_open or []:
        catalysts[p["ticker"]] = catalysts.get(p["ticker"], 0) + 1

    raw = {}
    for s in syms:
        m, x = metrics[s], o.get(s) or {}
        y0r, y1r = x.get("y0_rev"), x.get("y1_rev")
        fwd = (y1r / y0r - 1) if (y0r and y1r and y0r > 0) else None
        price, tgt, n = x.get("price") or m.get("last"), x.get("target_mean"), x.get("analysts") or 0
        upside = (tgt / price - 1) if (tgt and price and n >= 3) else None
        odd_target = upside is not None and upside > 3
        if odd_target:
            upside = 3.0                              # a 4x+ target is usually stale/mismatched data; cap it
        e0, e90 = x.get("y0_eps"), x.get("y0_eps_90d_ago")
        rev = ((e0 - e90) / abs(e90)) if (e0 is not None and e90) else None
        if rev is not None:
            rev = max(-1.0, min(1.0, rev))           # cap so one tiny base doesn't dominate
        c1, hi = m.get("chg_1m"), m.get("pct_from_52w_high")
        trend = None if c1 is None and hi is None else (c1 or 0) + 0.5 * (hi or 0)
        flags = []
        if e0 is not None and e0 < 0:
            flags.append("loss-making")
        if n < 3:
            flags.append("thin coverage" if n else "no analyst targets")
        if price is not None and price < 1:
            flags.append("under $1")
        if odd_target:
            flags.append("target data looks off")
        if fwd is not None and fwd > 1.5:
            flags.append("growth from a small base")
        raw[s] = {"symbol": s, "name": m["name"], "price": price, "currency": m.get("currency") or "", "fwd_growth": fwd,
                  "upside": upside, "revisions": rev, "trend": trend, "ttm_growth": x.get("revenue_growth_ttm"),
                  "analysts": n, "rating": (x.get("rating") or "").replace("_", " ") if x.get("rating") not in (None, "none") else "",
                  "chg_1m": c1, "chg_ytd": m.get("chg_ytd"), "earnings_date": x.get("earnings_date"),
                  "catalysts": catalysts.get(s, 0), "flags": flags}
    ranks = {k: _rank({s: r[k] for s, r in raw.items()}) for k in WEIGHTS}
    for s, r in raw.items():
        r["score"] = round(100 * sum(w * ranks[k][s] for k, w in WEIGHTS.items()), 1)
    rows = sorted(raw.values(), key=lambda r: r["score"], reverse=True)

    def pct(v, digits=0):
        return "–" if v is None else f"{v * 100:+.{digits}f}%"
    h = [f"<h2>Growth watchlist</h2><p class=sub>Tracked {E(label)} stocks ranked on growth signals: forward revenue "
         "growth (30%), analyst target upside (25%, 3+ analysts), 90-day estimate revisions (20%), price trend (15%) and "
         "recent revenue growth (10%). A screen to decide what to research, not a recommendation - check the flags.</p>",
         "<div class=tbl><table><tr><th>#</th><th class=n>Company</th><th>Score</th><th>Fwd revenue growth</th>"
         "<th>Target upside</th><th>EPS revisions 90d</th><th>1 month</th><th>YTD</th><th>Analysts</th><th>Next earnings</th>"
         "<th>Tracked plans</th><th class=n>Flags</th></tr>"]
    for i, r in enumerate(rows[:top], 1):
        h.append(f"<tr><td>{i}</td><td class=n><b>{E(r['symbol'])}</b> {E(r['name'])}</td><td>{r['score']}</td>"
                 f"<td>{pct(r['fwd_growth'])}</td><td>{pct(r['upside'])}</td><td>{pct(r['revisions'])}</td>"
                 f"<td>{pct(r['chg_1m'], 1)}</td><td>{pct(r['chg_ytd'])}</td>"
                 f"<td>{r['analysts'] or '–'}{(' · ' + E(r['rating'])) if r['rating'] else ''}</td>"
                 f"<td>{E(r['earnings_date'] or '–')}</td><td>{r['catalysts'] or '–'}</td><td class=n>{E(', '.join(r['flags']))}</td></tr>")
    h.append("</table></div>")
    return rows, "".join(h)
