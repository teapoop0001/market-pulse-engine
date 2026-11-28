"""Earnings season tracker: one rolling document per calendar quarter (by report date), archived when the quarter ends.

Sections: Claude's season summary, results reported this season (EPS vs estimate, revenue, share reaction, 8-K link),
the upcoming calendar with the bar each company must clear, and earnings headlines per company.
"""
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import re
import time

from . import REPORTS, db
from .analysis import write_earnings_brief
from .docs import publish, season_of
from .render import E, md_to_html, page
from .sources import companies, fetch_earnings, fetch_quote
from .util import fmt_big, iso, log, parse_iso, pct, utcnow

EARN_RE = re.compile(r"\b(earnings|results|quarter(?:ly)?|Q[1-4]|guidance|forecasts?|revenue|EPS|profits?|beats?|"
                     r"miss(?:es|ed)?|tops? (?:estimates|expectations)|sales|outlook|raises? (?:its )?(?:full-year|annual)|"
                     r"cuts? (?:its )?(?:full-year|annual))\b", re.I)
CACHE_HOURS = 3


def fmt_price(v) -> str:  # EPS: always 2 decimals
    return "—" if v is None else f"{v:,.2f}"


def _earnings_data(con, tickers, force: bool) -> dict:
    c = db.get_state(con, "earnings_cache")
    if c and not force and (utcnow() - parse_iso(c["fetched"])).total_seconds() < CACHE_HOURS * 3600:
        return c["data"]
    data = {t: v for t, v in fetch_earnings(tickers).items() if v and not v.get("error")}
    if data:
        db.set_state(con, "earnings_cache", {"fetched": iso(utcnow()), "data": data})
        return data
    return (c or {}).get("data", {})


def _rev_estimate(con, ticker: str, period_end: str | None, before: str) -> float | None:
    """Consensus revenue for that quarter from the last analyst snapshot taken before the report."""
    for r in con.execute("SELECT data FROM outlook WHERE ticker=? AND date < ? ORDER BY date DESC LIMIT 5", (ticker, before)):
        o = json.loads(r["data"])
        if o.get("q0_end") == period_end and o.get("q0_rev"):
            return o["q0_rev"]
    return None


def _reaction(rows, reported: str) -> float | None:
    """Close before the report day -> close after it (covers before-open and after-close reports)."""
    d = dt.date.fromisoformat(reported)
    days = [(dt.datetime.fromtimestamp(t).date(), c) for t, c, _ in rows]
    before = [c for day, c in days if day < d]
    after = [c for day, c in days if day > d]
    if not before or not after:
        return None
    return after[0] / before[-1] - 1


def build(cfg: dict, con, use_ai: bool = False, force: bool = False) -> None:
    comps = companies(cfg)
    today = dt.date.today()
    title, start, end = season_of(today)
    data = _earnings_data(con, list(comps), force)
    if not data:
        log("earnings: no data")
        return

    latest_outlook = {r["ticker"]: json.loads(r["data"]) for r in con.execute(
        "SELECT ticker, data FROM outlook o WHERE date = (SELECT max(date) FROM outlook WHERE ticker=o.ticker)")}

    reported = []
    for t, d in data.items():
        for h in d.get("history", []):
            if h.get("reported") and start.isoformat() <= h["reported"] <= today.isoformat():
                reported.append({"ticker": t, "name": comps[t]["name"], "theme": comps[t]["theme"], **h,
                                 "rev_est": _rev_estimate(con, t, h.get("period_end"), h["reported"])})
    reported.sort(key=lambda r: r["reported"], reverse=True)

    with cf.ThreadPoolExecutor(8) as ex:
        px = dict(ex.map(lambda t: (t, fetch_quote(t, t, "6mo")), {r["ticker"] for r in reported}))
    for r in reported:
        q = px.get(r["ticker"])
        r["move"] = _reaction(q["rows"], r["reported"]) if q and q.get("ok") else None
        f = con.execute("SELECT url FROM filings WHERE ticker=? AND description LIKE '%results of operations%' "
                        "AND filed BETWEEN date(?, '-3 day') AND date(?, '+3 day') ORDER BY filed LIMIT 1",
                        (r["ticker"], r["reported"], r["reported"])).fetchone()
        r["filing"] = f["url"] if f else None

    upcoming = []
    horizon = today + dt.timedelta(days=75)
    for t, d in data.items():
        n = d.get("next") or {}
        if n.get("date") and today.isoformat() <= n["date"] <= horizon.isoformat():
            o = latest_outlook.get(t) or {}
            rev30 = (o["y0_eps"] / o["y0_eps_30d_ago"] - 1) if o.get("y0_eps") and o.get("y0_eps_30d_ago") else None
            upcoming.append({"ticker": t, "name": comps[t]["name"], **n, "rev30": rev30})
    upcoming.sort(key=lambda u: u["date"])

    since = iso(dt.datetime.combine(start - dt.timedelta(days=7), dt.time()).astimezone(dt.timezone.utc))
    heads: dict = {}
    for a in con.execute("SELECT url,title,source,published,tickers FROM articles WHERE published >= ? AND tickers != '' "
                         "ORDER BY published DESC", (since,)):
        if not EARN_RE.search(a["title"]):
            continue
        for t in a["tickers"].split(","):
            if t in comps and len(heads.setdefault(t, [])) < 6 and a["title"] not in {x["title"] for x in heads[t]}:
                heads[t].append(dict(a))

    st = db.get_state(con, "earnings_doc") or {}
    if st.get("title") != title:
        st = {"title": title}
    if use_ai:
        brief = write_earnings_brief(
            title,
            [{"ticker": r["ticker"], "name": r["name"], "reported": r["reported"], "fiscal_q": r["fiscal_q"],
              "eps": r["eps"], "eps_est": r["eps_est"],
              "eps_surprise": round(r["surprise"] * 100, 1) if r["surprise"] is not None else None,
              "revenue": r["revenue"], "rev_est": r["rev_est"],
              "move": round(r["move"] * 100, 1) if r["move"] is not None else None} for r in reported],
            [{k: u.get(k) for k in ("ticker", "name", "date", "estimated", "eps_avg", "eps_low", "eps_high", "rev_avg")}
             for u in upcoming],
            [{"ticker": t, "title": a["title"], "source": a["source"], "date": (a["published"] or "")[:10]}
             for t, lst in heads.items() for a in lst], cfg)
        if brief:
            st.update(brief=brief, brief_at=dt.datetime.now().strftime("%b %d %I:%M %p"))

    html = render(title, start, end, reported, upcoming, heads, comps, st.get("brief"), st.get("brief_at"))
    out = REPORTS / "earnings.html"
    out.write_text(html, encoding="utf-8")
    key = json.dumps([reported, upcoming, {t: [a["title"] for a in v] for t, v in heads.items()}, st.get("brief")],
                     default=str, sort_keys=True)
    h = hashlib.sha1(key.encode()).hexdigest()
    if force or h != st.get("hash") or time.time() - (st.get("printed") or 0) > 6 * 3600:
        publish(cfg, "Earnings", title, out)
        st.update(hash=h, printed=time.time())
        log(f"earnings: {title}.pdf ({len(reported)} reported, {len(upcoming)} upcoming)")
    db.set_state(con, "earnings_doc", st)


def render(title, start, end, reported, upcoming, heads, comps, brief, brief_at) -> str:
    now = dt.datetime.now()
    beats = sum(1 for r in reported if (r["surprise"] or 0) > 0)
    misses = sum(1 for r in reported if r["surprise"] is not None and r["surprise"] < 0)
    b = [f"<h1>{E(title)}</h1><p class=sub>Results released {start:%b %d} to {end:%b %d, %Y} by tracked companies · "
         f"updated {now:%a %b %d, %I:%M %p} · {len(reported)} reported so far ({beats} beat / {misses} missed on EPS) · "
         f"{len(upcoming)} scheduled in the next 75 days</p>"]
    b.append(f"<div class='card brief'>{md_to_html(brief)}<p class=meta>Summary written {E(brief_at or '')}; tables below are live.</p></div>"
             if brief else "<div class=card><em>Season summary is written with the daily report run; tables below are live.</em></div>")

    soon = [u for u in upcoming if u["date"] <= (dt.date.today() + dt.timedelta(days=14)).isoformat()]
    b.append("<h2>Reporting in the next two weeks</h2>" + (_upcoming_table(soon) if soon else "<p class=sub>None scheduled.</p>"))

    b.append("<h2>Results reported this season</h2>")
    if reported:
        b.append("<div class=tbl><table><tr><th class=n>Company</th><th>Reported</th><th>Quarter</th><th>EPS</th><th>EPS est</th>"
                 "<th>Surprise</th><th>Revenue</th><th>Rev est</th><th>Rev vs est</th><th>Share move</th><th>Filing</th></tr>")
        for r in reported:
            s = r["surprise"]
            rv = (r["revenue"] / r["rev_est"] - 1) if r.get("revenue") and r.get("rev_est") else None
            mv = r["move"]
            b.append(f"<tr><td class=n><b>{E(r['name'])}</b> <small>{E(r['ticker'])}</small></td><td>{r['reported']}</td>"
                     f"<td>{E(r.get('fiscal_q') or '')}</td><td>{fmt_price(r['eps'])}</td><td>{fmt_price(r['eps_est'])}</td>"
                     f"<td class={'up' if (s or 0) >= 0 else 'down'}>{pct(s, 1)}</td><td>{fmt_big(r.get('revenue'))}</td>"
                     f"<td>{fmt_big(r.get('rev_est'))}</td><td class={'up' if (rv or 0) >= 0 else 'down'}>{pct(rv, 1)}</td>"
                     f"<td class={'up' if (mv or 0) >= 0 else 'down'}>{pct(mv, 1)}</td>"
                     f"<td>{'<a href=' + chr(39) + E(r['filing']) + chr(39) + ' target=_blank rel=noopener>8-K</a>' if r.get('filing') else '—'}</td></tr>")
        b.append("</table></div><p class=meta>Surprise = reported EPS vs consensus. Share move = close before the report day "
                 "to close after it. Rev est comes from analyst snapshots this system saved before the report, so it fills in going forward.</p>")
    else:
        b.append("<p class=sub>No tracked company has reported yet this season.</p>")

    later = [u for u in upcoming if u not in soon]
    if later:
        b.append("<h2>Later on the calendar</h2>" + _upcoming_table(later))

    b.append("<h2>Earnings headlines by company</h2>")
    order = [r["ticker"] for r in reported] + [u["ticker"] for u in upcoming]
    order += [t for t in heads if t not in order]
    seen = set()
    blocks = []
    for t in order:
        if t in seen or t not in heads:
            continue
        seen.add(t)
        blocks.append(f"<div class=card><b>{E(comps[t]['name'])}</b> <span class=meta>{E(t)}</span><ul class=plain>" + "".join(
            f"<li><a href='{E(a['url'])}' target=_blank rel=noopener>{E(a['title'])}</a> <span class=meta>{E(a['source'])} · "
            f"{(a['published'] or '')[:10]}</span></li>" for a in heads[t]) + "</ul></div>")
    b.append("".join(blocks) or "<p class=sub>No earnings headlines yet.</p>")
    b.append("<p class=foot>Data: Yahoo Finance (EPS actual/estimate, report dates, revenue, consensus), SEC EDGAR (8-K item 2.02), "
             "specialist outlets + Google News. Summary by Claude from this data only. Not investment advice.</p>")
    return page(title, "".join(b), active="earnings.html")


def _upcoming_table(rows) -> str:
    h = ("<div class=tbl><table><tr><th class=n>Company</th><th>Date</th><th>EPS est (range)</th><th>Revenue est</th>"
         "<th>FY EPS est. 30d</th></tr>")
    for u in rows:
        lo, hi = u.get("eps_low"), u.get("eps_high")
        rng = f" ({fmt_price(lo)} to {fmt_price(hi)})" if lo is not None and hi is not None and lo != hi else ""
        r30 = u.get("rev30")
        h += (f"<tr><td class=n><b>{E(u['name'])}</b> <small>{E(u['ticker'])}</small></td>"
              f"<td>{u['date']}{' (est.)' if u.get('estimated') else ''}</td><td>{fmt_price(u.get('eps_avg'))}{rng}</td>"
              f"<td>{fmt_big(u.get('rev_avg'))}</td><td class={'up' if (r30 or 0) >= 0 else 'down'}>{pct(r30, 1)}</td></tr>")
    return h + "</table></div>"
