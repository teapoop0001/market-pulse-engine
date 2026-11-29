"""Dividends for the Invest search: yield, yearly rate, how often it pays and how much each time, the last and next
ex-dividend dates, the next payment date, payout ratio, growth, and the recent payments - for every stock and ETF.

Sources (tested 2026-11-29; public, no login):
  - Yahoo Finance batch quote (query2.finance.yahoo.com/v7/finance/quote, ~150 symbols a call, with the crumb the app's
    other Yahoo calls already use): dividendRate + dividendYield (the company's current yearly rate and the forward
    yield), trailingAnnualDividendRate/Yield (what was actually paid over the last 12 months), dividendDate (the next
    or latest payment date), epsTrailingTwelveMonths (for the payout ratio). Refreshed every run, cheap.
  - Yahoo chart dividend events (v8/finance/chart/<T>?range=10y&interval=1wk&events=div; monthly bars drop payments): every payment with its
    ex-dividend date and amount (split-adjusted). Gives the payment schedule (monthly / quarterly / ...), each payment's
    size, special one-off payments, growth, and how many years in a row the yearly total has risen. Refreshed weekly
    for dividend payers, a few hundred per run, biggest first.
  (Nasdaq's dividend API returns 403 to scripts, so it isn't used.)
Output: attached to each stock's search card (data/s shards) by app_feed.write_search as r["div"]."""
import datetime as dt
import json
import statistics
import time
import urllib.parse

from . import DATA
from .util import http_get, log

CACHE = DATA / "dividends"


def _quotes(tickers: list[str]) -> dict:
    from .sources import _yahoo_session
    op, crumb = _yahoo_session()
    if not op:
        return {}
    out = {}
    for i in range(0, len(tickers), 150):
        chunk = tickers[i:i + 150]
        u = ("https://query2.finance.yahoo.com/v7/finance/quote?symbols=" + urllib.parse.quote(",".join(chunk)) + "&crumb=" + urllib.parse.quote(crumb) +
             "&fields=dividendRate,dividendYield,trailingAnnualDividendRate,trailingAnnualDividendYield,dividendDate,epsTrailingTwelveMonths,regularMarketPrice,quoteType")
        try:
            for q in json.loads(http_get(u, opener=op, timeout=40))["quoteResponse"]["result"]:
                out[q["symbol"]] = {"rate": q.get("dividendRate"), "yield": q.get("dividendYield"), "t_rate": q.get("trailingAnnualDividendRate"),
                                    "t_yield": q.get("trailingAnnualDividendYield"), "pay": q.get("dividendDate"), "eps": q.get("epsTrailingTwelveMonths"),
                                    "price": q.get("regularMarketPrice"), "type": q.get("quoteType")}
        except Exception as e:  # noqa: BLE001
            log(f"dividends: quote batch {i} failed: {e}")
        time.sleep(0.4)
    return out


def _history(t: str) -> list:
    """[(ex-date 'YYYY-MM-DD', amount)] oldest first, ~10 years."""
    j = json.loads(http_get("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(t) + "?range=10y&interval=1wk&events=div", timeout=30))
    ev = ((j["chart"]["result"] or [{}])[0].get("events") or {}).get("dividends") or {}
    rows = sorted((dt.datetime.fromtimestamp(v["date"], dt.timezone.utc).strftime("%Y-%m-%d"), round(v["amount"], 6)) for v in ev.values() if v.get("amount"))
    return rows


FREQ = [(8, "Monthly", 12), (3.4, "Quarterly", 4), (2.6, "Every 4 months", 3), (1.6, "Twice a year", 2), (0, "Once a year", 1)]


def analyse(hist: list, today: dt.date) -> dict:
    """Schedule, per-payment amount, specials, growth and raise streak from the payment history."""
    if not hist:
        return {}
    dates = [dt.date.fromisoformat(d) for d, _ in hist]
    amts = [a for _, a in hist]
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    regular_gap = statistics.median(gaps[-8:]) if gaps else 365
    per_year = 365 / regular_gap if regular_gap else 1
    freq = next((name for lim, name, _ in FREQ if per_year >= lim), "Irregular")
    n_year = next((n for lim, _, n in FREQ if per_year >= lim), 1)
    recent = amts[-max(3, n_year):]
    typical = statistics.median(recent)
    special = [i for i, a in enumerate(amts) if a > typical * 1.8 and len(amts) > 3]          # one-off payments, far above the regular one
    reg = [(d, a) for i, (d, a) in enumerate(zip(dates, amts)) if i not in special]
    y1 = today - dt.timedelta(days=365)
    y2 = today - dt.timedelta(days=730)
    last12 = sum(a for d, a in reg if d > y1)
    prev12 = sum(a for d, a in reg if y2 < d <= y1)
    years: dict = {}
    per: dict = {}
    for d, a in reg:
        years[d.year] = years.get(d.year, 0) + a
        per.setdefault(d.year, []).append(a)
    full = [y for y in sorted(years) if y < today.year and y > dates[0].year]                  # complete calendar years only
    # raise streak: the regular per-payment amount (median within the year) going up year after year, so a payment that
    # slips from late December into January can't fake or break a raise
    med = {y: statistics.median(v) for y, v in per.items()}
    chk = full + ([today.year] if today.year in med and full else [])
    streak = 0
    for y in reversed(chk):
        if y - 1 in med and med[y] > med[y - 1] * 1.001:
            streak += 1
        elif y == today.year and y - 1 in med and med[y] >= med[y - 1] * 0.999:
            continue                                                                            # this year so far: no raise yet isn't a cut
        else:
            break
    # growth: this regular payment vs the regular payment one year earlier (12-month sums depend on where payments fall)
    ra = [x for _, x in reg]
    growth = round((ra[-1] / ra[-1 - n_year] - 1) * 100, 1) if len(ra) > n_year and ra[-1 - n_year] else None
    last_d = dates[-1]
    stale = (today - last_d).days > max(400, regular_gap * 2.5)                                  # stopped paying
    nxt = None if stale else (last_d + dt.timedelta(days=round(regular_gap))).isoformat()
    return {"freq": "Stopped" if stale else freq, "n": n_year, "each": round(amts[-1], 4), "typical": round(typical, 4), "last_ex": hist[-1][0],
            "next_ex_est": nxt if nxt and nxt >= today.isoformat() else None, "last12": round(last12, 4),
            "growth": growth if not stale else None, "streak": streak, "streak_max": streak >= len(chk) - 1,
            "since": hist[0][0][:4], "special": [[hist[i][0], round(amts[i], 4)] for i in special[-3:]],
            "recent": [[d, round(a, 4)] for d, a in hist[-12:]][::-1], "years": [[y, round(years[y], 4)] for y in full[-6:]]}


def run(tickers: list[str], max_hist: int = 400, max_age_days: int = 7) -> int:
    CACHE.mkdir(parents=True, exist_ok=True)
    today = dt.date.today()
    q = _quotes(tickers)
    if q:
        (CACHE / "_quotes.json").write_text(json.dumps({"date": today.isoformat(), "q": q}), encoding="utf-8")
    else:
        try:
            q = json.loads((CACHE / "_quotes.json").read_text(encoding="utf-8"))["q"]
        except (OSError, ValueError):
            q = {}
    payers = [t for t in tickers if (q.get(t) or {}).get("rate") or (q.get(t) or {}).get("t_rate") or (q.get(t) or {}).get("type") in ("ETF", "MUTUALFUND")]
    done, now = 0, time.time()
    for t in payers:                                 # tickers arrive biggest first
        if done >= max_hist:
            break
        f = CACHE / f"{t}.json"
        if f.exists() and now - f.stat().st_mtime < max_age_days * 86400:
            continue
        try:
            f.write_text(json.dumps(_history(t)), encoding="utf-8")
            done += 1
        except Exception as e:  # noqa: BLE001
            log(f"dividends: {t} history failed: {e}")
        time.sleep(0.3)
    log(f"dividends: {len(q)} quotes, {len(payers)} payers, {done} histories refreshed")
    return len(payers)


def card(t: str, q: dict | None = None, today: dt.date | None = None) -> dict | None:
    """The compact record for one ticker's search card, or None if there's nothing to say."""
    today = today or dt.date.today()
    if q is None:
        q = (_load_quotes().get(t) or {})
    hist = []
    f = CACHE / f"{t}.json"
    if f.exists():
        try:
            hist = [tuple(x) for x in json.loads(f.read_text(encoding="utf-8"))]
        except ValueError:
            hist = []
    if not q and not hist:
        return None
    a = analyse(hist, today) if hist else {}
    rate = q.get("rate") or q.get("t_rate") or (a.get("last12") if a.get("freq") not in (None, "Stopped") else None)   # ETFs: what they paid over 12 months
    if not rate and not a:
        return {"none": 1}
    pay = q.get("pay")
    pay_d = dt.datetime.fromtimestamp(pay, dt.timezone.utc).date().isoformat() if pay else None
    price = q.get("price")
    y = q.get("yield")
    if y is None and rate and price:
        y = rate / price * 100
    t_y = q.get("t_yield")
    eps = q.get("eps")
    out = {"rate": rate and round(rate, 4), "yield": y is not None and round(y, 2) or None, "t_rate": (q.get("t_rate") or a.get("last12") or None) and round(q.get("t_rate") or a.get("last12"), 4),
           "t_yield": t_y is not None and round(t_y * 100, 2) or None, "pay": pay_d,
           "payout": round(q["t_rate"] / eps * 100) if q.get("t_rate") and eps and eps > 0 else None}
    out.update(a)
    if a.get("freq") == "Stopped":
        out["rate"] = out["yield"] = None
    return out


_Q: dict = {}


def _load_quotes() -> dict:
    if "q" not in _Q:
        try:
            _Q["q"] = json.loads((CACHE / "_quotes.json").read_text(encoding="utf-8"))["q"]
        except (OSError, ValueError):
            _Q["q"] = {}
    return _Q["q"]


if __name__ == "__main__":          # python -m pulse.dividends KO O AAPL   (one-off test)
    import sys
    ts = sys.argv[1:]
    run(ts, max_hist=len(ts), max_age_days=0)
    _Q.clear()
    for t in ts:
        print(t, json.dumps(card(t)))
