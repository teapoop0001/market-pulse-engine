"""HTML rendering: period reports, live news page, companies & plans page, index."""
import datetime as dt
import html
import re

from . import REPORTS
from .util import fmt_big, fmt_price, parse_iso, pct

E = html.escape

CSS = """
:root{--bg:#f7f7f5;--card:#fff;--ink:#1c1c1a;--muted:#6b6b66;--line:#e4e3de;--up:#1a7f4b;--down:#c0392b;--accent:#8a5a00;--flag:#fff3d6;--chip:#efeee9;--niche:#2f5d9e}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--card:#1e1e1c;--ink:#ececea;--muted:#9a9a94;--line:#2e2e2b;--up:#4cc38a;--down:#f0776a;--accent:#e0b05c;--flag:#3a2f17;--chip:#2a2a27;--niche:#8fb4ee}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 -apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px 60px}h1{font-size:26px;margin:0}h2{font-size:19px;margin:30px 0 10px;border-bottom:1px solid var(--line);padding-bottom:6px}
h3{font-size:13px;margin:18px 0 6px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em}
nav{display:flex;gap:14px;flex-wrap:wrap;font-size:14px;margin:6px 0 18px}nav a{color:var(--muted)}nav a.on{color:var(--ink);font-weight:600}
.sub{color:var(--muted);margin:4px 0 8px}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 18px;margin:14px 0}
.brief h2{border:0;margin:18px 0 6px;font-size:17px}.brief ul{margin:4px 0 8px;padding-left:20px}
.tag{display:inline-block;font-size:11px;padding:2px 7px;border-radius:99px;border:1px solid var(--line);color:var(--muted);margin-left:8px;vertical-align:middle;font-weight:500}
.tag.primary{color:var(--accent);border-color:var(--accent)}.tag.niche{color:var(--niche);border-color:var(--niche);margin-left:4px}
.chip{display:inline-block;font-size:11px;padding:1px 6px;border-radius:4px;background:var(--chip);color:var(--muted);margin-right:4px}
.tbl{width:100%;overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:14px}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}th{color:var(--muted);font-weight:500;font-size:12px}
td.n,th.n{text-align:left;white-space:normal}td.n small{color:var(--muted)}.up{color:var(--up)}.down{color:var(--down)}
tr.flagged{background:var(--flag)}.flags{font-size:12px;color:var(--accent)}
.spark polyline{fill:none;stroke-width:1.5}.spark.up polyline{stroke:var(--up)}.spark.down polyline{stroke:var(--down)}
ol.news,ul.plain{padding-left:20px;margin:6px 0}ol.news li,ul.plain li{margin:7px 0}.meta{color:var(--muted);font-size:12px}
.sum{color:var(--muted);font-size:13px;margin-top:2px}
a{color:inherit;text-decoration-color:var(--muted)}a:hover{color:var(--accent)}.foot{color:var(--muted);font-size:12px;margin-top:30px}
.q{font-weight:600;margin:14px 0 4px}.st{font-size:11px;padding:1px 6px;border-radius:4px;margin-right:6px;background:var(--chip)}
.st.delayed,.st.cancelled,.st.scaled_back,.st.overdue{color:var(--down)}.st.achieved,.st.expanded,.st.on_track{color:var(--up)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px}.grid .card{margin:0}
.kv{display:grid;grid-template-columns:auto 1fr;gap:2px 12px;font-size:13px}.kv span:nth-child(odd){color:var(--muted)}
.filters button{font:inherit;font-size:13px;border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:99px;padding:3px 10px;margin:0 6px 6px 0;cursor:pointer}
.filters button.on{border-color:var(--accent);color:var(--accent)}
.live{border-left:4px solid var(--accent)}.live h2{margin-top:6px}.spec{color:var(--accent);font-weight:600}
.pill{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:99px;margin-right:6px}
.pill.deal{background:#e3f1e8;color:#1a7f4b}.pill.talk{background:#fff3d6;color:#8a5a00}
@page{margin:12mm}@media print{body{font-size:13px}main{max-width:none;padding:0}nav,.filters{display:none}.card,tr,li{break-inside:avoid}h2,h3{break-after:avoid}}
"""

NAV = [("index.html", "Reports"), ("live.html", "Live news"), ("companies.html", "Companies & plans"),
       ("latest-daily.html", "Latest daily"), ("latest-weekly.html", "Weekly"), ("latest-monthly.html", "Monthly"),
       ("latest-yearly.html", "Yearly"), ("earnings.html", "Earnings")]


def page(title: str, body: str, active: str = "", refresh: int | None = None) -> str:
    nav = "".join(f"<a href='{h}' class='{'on' if h == active else ''}'>{t}</a>" for h, t in NAV)
    meta = f"<meta http-equiv=refresh content='{refresh}'>" if refresh else ""
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"{meta}<title>{E(title)}</title><style>{CSS}</style></head><body><main><nav>{nav}</nav>{body}</main></body></html>")


def sparkline(vals, w=90, h=22) -> str:
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    rng = hi - lo or 1
    pts = " ".join(f"{i * w / (len(vals) - 1):.1f},{h - 2 - (v - lo) / rng * (h - 4):.1f}" for i, v in enumerate(vals))
    return f'<svg class="spark {"up" if vals[-1] >= vals[0] else "down"}" viewBox="0 0 {w} {h}" width="{w}" height="{h}"><polyline points="{pts}"/></svg>'


def md_to_html(md: str) -> str:
    out, depth, table = [], 0, []

    def flush_table():
        rows = [r for r in table if not re.fullmatch(r"\|?[\s:|-]+\|?", r)]   # drop the |---|---| separator
        if rows:
            cells = [[c.strip() for c in r.strip().strip("|").split("|")] for r in rows]
            h = "<div class=tbl><table><tr>" + "".join(f"<th class=n>{c}</th>" for c in cells[0]) + "</tr>"
            h += "".join("<tr>" + "".join(f"<td class=n>{c}</td>" for c in r) + "</tr>" for r in cells[1:])
            out.append(h + "</table></div>")
        table.clear()

    for line in md.splitlines():
        s = line.rstrip()
        esc = E(s)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"\[(.+?)\]\((https?://[^)\s]+)\)", r'<a href="\2" target=_blank rel=noopener>\1</a>', esc)
        if s.lstrip().startswith("|"):
            while depth:
                out.append("</ul>")
                depth -= 1
            table.append(esc)
            continue
        if table:
            flush_table()
        m_h = re.match(r"^(#{1,4})\s+(.*)", esc)
        m_li = re.match(r"^(\s*)[-*]\s+(.*)", esc)
        if m_li:
            want = 1 + len(m_li.group(1)) // 2
            while depth < want:
                out.append("<ul>")
                depth += 1
            while depth > want:
                out.append("</ul>")
                depth -= 1
            out.append(f"<li>{m_li.group(2)}</li>")
            continue
        while depth:
            out.append("</ul>")
            depth -= 1
        if m_h:
            lvl = min(4, len(m_h.group(1)) + 1)
            out.append(f"<h{lvl}>{m_h.group(2)}</h{lvl}>")
        elif s:
            out.append(f"<p>{esc}</p>")
    if table:
        flush_table()
    out += ["</ul>"] * depth
    return "\n".join(out)


def story_li(s: dict, show_theme: bool = False, theme_names: dict | None = None) -> str:
    pub = s.get("published")
    if isinstance(pub, str):
        pub = parse_iso(pub)
    when = pub.astimezone().strftime("%b %d %I:%M %p") if pub else ""
    more = f" · {s['coverage']} outlets" if s.get("coverage", 1) > 1 else ""
    niche = "<span class='tag niche'>niche</span>" if s.get("origin") == "niche" else ""
    if s.get("rumor"):
        niche += "<span class='tag' title='Unverified claim by an individual; kept to under 1% of coverage'>unverified</span>"
    tick = "".join(f"<span class=chip>{E(t)}</span>" for t in (s.get("tickers") or [])[:4])
    th = f"<span class=chip>{E(theme_names.get(s['theme'], s['theme']))}</span>" if show_theme and theme_names else ""
    summ = s.get("summary") or ""
    summ = f"<div class=sum>{E(summ[:220])}{'…' if len(summ) > 220 else ''}</div>" if summ and s.get("origin") == "niche" else ""
    return (f"<li data-theme='{E(s.get('theme', ''))}'><a href='{E(s.get('link') or s.get('url', ''))}' target=_blank rel=noopener>{E(s['title'])}</a>{niche}"
            f"{summ}<div class=meta>{th}{tick}{E(s['source'])} · {when}{more}</div></li>")


# ------------------------------------------------------------ plans helpers
def target_key(t: str):
    t = (t or "").strip()
    m = re.match(r"Q([1-4])\s+(\d{4})", t)
    if m:
        return (int(m.group(2)), int(m.group(1)))
    m = re.match(r"H([12])\s+(\d{4})", t)
    if m:
        return (int(m.group(2)), 2 if m.group(1) == "1" else 4)
    m = re.search(r"(\d{4})", t)
    if m:
        return (int(m.group(1)), 4.5)
    return (9999, 9)


def current_q():
    d = dt.date.today()
    return (d.year, (d.month - 1) // 3 + 1)


def plan_li(p: dict, names: dict) -> str:
    st = p["status"]
    overdue = st not in ("achieved", "cancelled") and target_key(p["target"]) < current_q()
    badge = f"<span class='st {'overdue' if overdue else st}'>{'overdue?' if overdue else st.replace('_', ' ')}</span>"
    return (f"<li>{badge}<b>{E(p['ticker'])}</b> {E(p['plan'])} <span class=meta>· {E(p['category'])} · {E(p['basis'])} · "
            f"<a href='{E(p['source_url'])}' target=_blank rel=noopener>source</a> · first seen {p['first_seen'][:10]}</span></li>")


def plans_by_quarter(plans: list[dict], names: dict) -> str:
    groups: dict = {}
    for p in plans:
        groups.setdefault(p["target"] or "unspecified", []).append(p)
    out = []
    for tgt in sorted(groups, key=target_key):
        out.append(f"<div class=q>{E(tgt)}</div><ul class=plain>" + "".join(plan_li(p, names) for p in groups[tgt]) + "</ul>")
    return "".join(out) or "<p class=sub>No plans tracked yet. They are added automatically as companies announce or outlets report them.</p>"


def outlook_table(rows: list[dict]) -> str:
    h = ("<div class=tbl><table><tr><th class=n>Company</th><th>Next earnings</th><th>Qtr EPS est</th><th>Qtr rev est</th>"
         "<th>FY EPS growth</th><th>Next FY growth</th><th>FY EPS rev. 30d</th><th>Target vs price</th><th>Rating</th></tr>")
    for r in rows:
        o = r["o"]
        if not o or o.get("error"):
            continue
        rev30 = (o["y0_eps"] / o["y0_eps_30d_ago"] - 1) if o.get("y0_eps") and o.get("y0_eps_30d_ago") else None
        up = (o["target_mean"] / o["price"] - 1) if o.get("target_mean") and o.get("price") else None
        ed = o.get("earnings_date") or "—"
        soon = ""
        if o.get("earnings_date"):
            days = (dt.date.fromisoformat(o["earnings_date"]) - dt.date.today()).days
            if 0 <= days <= 14:
                soon = " flagged"
        h += (f"<tr class='{soon}'><td class=n><b>{E(r['name'])}</b> <small>{E(r['ticker'])}</small></td>"
              f"<td>{E(ed)}{'*' if o.get('earnings_estimated') else ''}</td><td>{fmt_price(o.get('q0_eps'))}</td>"
              f"<td>{fmt_big(o.get('q0_rev'))}</td><td>{pct(o.get('y0_growth'), 1)}</td><td>{pct(o.get('y1_growth'), 1)}</td>"
              f"<td class={'up' if (rev30 or 0) >= 0 else 'down'}>{pct(rev30, 1)}</td>"
              f"<td>{pct(up, 1)}</td><td>{E((o.get('rating') or '—').replace('_', ' '))}</td></tr>")
    return h + "</table></div><p class=meta>* estimated date. Highlighted = reports within 14 days. FY EPS rev. 30d = change in the consensus full-year EPS estimate over 30 days (estimates rising or falling).</p>"


# ------------------------------------------------------------ period report
def render_report(period: str, label: str, run_at: dt.datetime, themes_out, brief, failed, outlook_by_theme,
                  plans_changed, plans_upcoming, filings, names, deals=None, talks=None, deal_fils=None,
                  title: str | None = None, subtitle: str = "commodities first · niche + major sources + SEC filings",
                  extra_html: str = "") -> str:
    plabel = {"daily": "1D", "weekly": "1W", "monthly": "1M", "yearly": "1Y"}[period]
    b = [f"<h1>{E(title or label + ' Market Pulse')}</h1><p class=sub>Full report {run_at:%A, %B %d, %Y · %I:%M %p} · {E(subtitle)}</p>",
         LIVE_MARKER]
    b.append(f"<div class='card brief'>{md_to_html(brief)}</div>" if brief else
             "<div class=card><em>Analyst brief unavailable this run (see logs/market_pulse.log). All data below is complete.</em></div>")
    for t in themes_out:
        primary = t["focus"] == "primary"
        b.append(f"<h2>{E(t['name'])}<span class='tag {t['focus']}'>{t['focus']} focus</span></h2>")
        for g in t["groups_out"]:
            rows = g["metrics"] if primary else ([m for m in g["metrics"] if m["flags"]] or
                                                 sorted(g["metrics"], key=lambda m: abs(m["z"]), reverse=True)[:5])
            if not primary:
                rows = sorted(rows, key=lambda m: abs(m["z"]), reverse=True)
            sub = " — notable movers" if not primary and len(rows) < len(g["metrics"]) else ""
            b.append(f"<h3>{E(g['name'])}{sub}</h3><div class=tbl><table><tr><th class=n>Asset</th><th>Last</th><th>{plabel}</th>"
                     f"<th>1M</th><th>{'YTD' if period != 'yearly' else '1Y'}</th><th>vs 52w hi</th><th>σ</th><th>Trend</th></tr>")
            for m in rows:
                cp = m["chg_period"] or 0
                b.append(f"<tr class='{'flagged' if m['flags'] else ''}'><td class=n><b>{E(m['name'])}</b> <small>{E(m['symbol'])}</small>"
                         + (f"<div class=flags>{' · '.join(m['flags'])}</div>" if m["flags"] else "")
                         + f"</td><td>{fmt_price(m['last'])}</td><td class={'up' if cp >= 0 else 'down'}>{pct(m['chg_period'])}</td>"
                         f"<td>{pct(m['chg_1m'], 1)}</td><td>{pct(m['chg_ytd'] if period != 'yearly' else m['chg_1y'], 1)}</td>"
                         f"<td>{pct(m['pct_from_52w_high'], 1)}</td><td>{m['z']:+.1f}</td><td>{sparkline(m['spark'])}</td></tr>")
            b.append("</table></div>")
        if outlook_by_theme.get(t["id"]):
            b.append("<h3>Company outlook (analyst consensus)</h3>" + outlook_table(outlook_by_theme[t["id"]]))
        n_top = 12 if primary else 7
        b.append("<h3>Top stories</h3><ol class=news>" + "".join(story_li(s) for s in t["stories"][:n_top]) + "</ol>")
        niche = [s for s in t["stories"] if s.get("origin") == "niche" and s not in t["stories"][:n_top]][: (8 if primary else 5)]
        if niche:
            b.append("<h3>More from specialist sources</h3><ol class=news>" + "".join(story_li(s) for s in niche) + "</ol>")

    if deals or talks or deal_fils:
        b.append(f"<h2>Deals this {'session' if period == 'daily' else period[:-2]}</h2>" + deals_block(deals or [], talks or [], deal_fils or []))
    if extra_html:
        b.append(extra_html)
    b.append("<h2>Company plans & milestones</h2>")
    if plans_changed:
        b.append(f"<h3>New or changed this {'session' if period == 'daily' else period[:-2]}</h3><ul class=plain>"
                 + "".join(plan_li(p, names) for p in plans_changed) + "</ul>")
    b.append("<h3>Pipeline by expected timing</h3>" + plans_by_quarter(plans_upcoming, names))
    if filings:
        b.append("<h2>SEC filings</h2><ul class=plain>" + "".join(
            f"<li><b>{E(f['ticker'])}</b> {E(f['form'])} · {E(f['description'])} <span class=meta>· {f['filed']} · "
            f"<a href='{E(f['url'])}' target=_blank rel=noopener>filing</a></span></li>" for f in filings[:40]) + "</ul>")
    if failed:
        b.append(f"<p class=meta>No price data this run for: {E(', '.join(failed))}</p>")
    b.append("<p class=foot>Prices: Yahoo Finance (may be delayed; futures are front-month). Estimates: Yahoo analyst consensus. "
             "News: specialist outlets (marked niche) + Google News. Filings: SEC EDGAR. Plans are extracted by Claude from "
             "those sources and each links to its source. σ = move ÷ typical move for that asset; |σ| ≥ 2 is unusual. Not investment advice.</p>")
    return page(f"{label} Market Pulse {run_at:%Y-%m-%d}", "".join(b), active=f"latest-{period}.html")


LIVE_MARKER = "<!--LIVE-->"


def filing_li(f: dict) -> str:
    return (f"<li><b>{E(f['ticker'])}</b> {E(f['form'])} · {E(f['description'])} <span class=meta>· {f['filed']} · "
            f"<a href='{E(f['url'])}' target=_blank rel=noopener>filing</a></span></li>")


def deals_block(deals: list[dict], talks: list[dict], deal_fils: list[dict], n_deal: int = 25, n_talk: int = 15) -> str:
    out = []
    if deals:
        out.append("<h3>Announced & completed</h3><ol class=news>" + "".join(
            story_li(s).replace("'>", "'><span class='pill deal'>DEAL</span>", 1) for s in deals[:n_deal]) + "</ol>")
    if deal_fils:
        out.append("<h3>Deal filings (SEC)</h3><ul class=plain>" + "".join(filing_li(f) for f in deal_fils[:20]) + "</ul>")
    if talks:
        out.append("<h3>In the works: reported talks & rumours (unconfirmed)</h3><ol class=news>" + "".join(
            story_li(s).replace("'>", "'><span class='pill talk'>TALK</span>", 1) for s in talks[:n_talk]) + "</ol>")
    return "".join(out) or "<p class=sub>No deals detected.</p>"


def render_live_section(as_of: dt.datetime, since: dt.datetime, quotes: list[dict], base_snap: dict, deals, talks,
                        deal_fils, plan_events, stories, filings, caps: dict) -> str:
    """The block injected at the top of a rolling report: everything new since the full report was written."""
    since_l = since.astimezone()
    b = [f"<div class='card live'><h2>Live updates</h2><p class=sub>Refreshed {as_of:%a %b %d, %I:%M %p} · "
         f"everything new since the full report ({since_l:%a %b %d, %I:%M %p}) · newest information first</p>"]
    if quotes:
        b.append("<h3>Market snapshot</h3><div class=tbl><table><tr><th class=n>Asset</th><th>Last</th><th>Today</th><th>Since report</th></tr>")
        for q in quotes:
            if q["last"] is None:
                continue
            ref = base_snap.get(q["symbol"])
            since_chg = (q["last"] / ref - 1) if ref else None
            cd = q["chg_day"] or 0
            sc = since_chg or 0
            b.append(f"<tr><td class=n><b>{E(q['name'])}</b> <small>{E(q['symbol'])}</small></td><td>{fmt_price(q['last'])}</td>"
                     f"<td class={'up' if cd >= 0 else 'down'}>{pct(q['chg_day'])}</td>"
                     f"<td class={'up' if sc >= 0 else 'down'}>{pct(since_chg)}</td></tr>")
        b.append("</table></div>")
    b.append("<h3>New deals</h3>" + (deals_block(deals, talks, deal_fils, caps["deals"], caps["talks"])
                                       if (deals or talks or deal_fils) else "<p class=sub>No new deals since the report.</p>"))
    if plan_events:
        b.append("<h3>Company plan changes</h3><ul class=plain>" + "".join(
            f"<li><span class='st {E(e['status'])}'>{E(e['status'].replace('_', ' '))}</span><b>{E(e['ticker'])}</b> {E(e['plan'])} "
            f"<span class=meta>· {E(e['note'] or '')} · <a href='{E(e['source_url'])}' target=_blank rel=noopener>source</a> · {e['date'][:10]}</span></li>"
            for e in plan_events[:caps["plans"]]) + "</ul>")
    b.append("<h3>Biggest new stories</h3>" + ("<ol class=news>" + "".join(story_li(s) for s in stories[:caps["stories"]]) + "</ol>"
                                               if stories else "<p class=sub>Nothing new yet.</p>"))
    if filings:
        b.append("<h3>New SEC filings</h3><ul class=plain>" + "".join(filing_li(f) for f in filings[:caps["filings"]]) + "</ul>")
    b.append("</div>")
    return "".join(b)


# ------------------------------------------------------------ live page
def render_live(top: list[dict], stream: list[dict], filings: list[dict], theme_names: dict, run_at: dt.datetime) -> str:
    btns = "<button class=on data-f=''>All</button>" + "".join(
        f"<button data-f='{E(k)}'>{E(v)}</button>" for k, v in theme_names.items())
    b = [f"<h1>Live news</h1><p class=sub>Updated {run_at:%b %d %I:%M %p} · refreshes every 10 minutes · "
         f"{len(stream)} stories in the last 24 hours from {len({s['source'] for s in stream})} outlets</p>",
         f"<div class=filters>{btns}</div>",
         "<h2>Most important right now</h2><ol class=news>" + "".join(story_li(s, True, theme_names) for s in top) + "</ol>"]
    if filings:
        b.append("<h2>New SEC filings</h2><ul class=plain>" + "".join(
            f"<li><b>{E(f['ticker'])}</b> {E(f['form'])} · {E(f['description'])} <span class=meta>· {f['filed']} · "
            f"<a href='{E(f['url'])}' target=_blank rel=noopener>filing</a></span></li>" for f in filings) + "</ul>")
    b.append("<h2>Everything, newest first</h2><ol class=news>" + "".join(story_li(s, True, theme_names) for s in stream) + "</ol>")
    b.append("""<script>
document.querySelectorAll('.filters button').forEach(btn=>btn.onclick=()=>{
 document.querySelectorAll('.filters button').forEach(x=>x.classList.toggle('on',x===btn));
 const f=btn.dataset.f;document.querySelectorAll('li[data-theme]').forEach(li=>li.style.display=(!f||li.dataset.theme===f)?'':'none');});
</script>""")
    return page("Live Market News", "".join(b), active="live.html", refresh=600)


# ------------------------------------------------------------ companies page
def render_companies(comps: dict, outlook: dict, plans: list[dict], filings: list[dict], recent: dict, theme_names: dict,
                     run_at: dt.datetime) -> str:
    b = [f"<h1>Companies & plans</h1><p class=sub>What each tracked company is expected to do, quarter by quarter · updated {run_at:%b %d %I:%M %p}</p>",
         "<div class=card><b>Plan pipeline, all companies</b>" + plans_by_quarter(
             [p for p in plans if p["status"] not in ("achieved", "cancelled")], {}) + "</div>"]
    by_theme: dict = {}
    for t, c in comps.items():
        by_theme.setdefault(c["theme"], []).append(t)
    for th, tickers in by_theme.items():
        b.append(f"<h2>{E(theme_names.get(th, th))}</h2><div class=grid>")
        for t in tickers:
            o = outlook.get(t) or {}
            kv = []
            if o and not o.get("error"):
                up = (o["target_mean"] / o["price"] - 1) if o.get("target_mean") and o.get("price") else None
                rev30 = (o["y0_eps"] / o["y0_eps_30d_ago"] - 1) if o.get("y0_eps") and o.get("y0_eps_30d_ago") else None
                kv = [("Next earnings", (o.get("earnings_date") or "—") + (" (est.)" if o.get("earnings_estimated") else "")),
                      (f"Qtr EPS / rev est ({o.get('q0_end') or ''})", f"{fmt_price(o.get('q0_eps'))} / {fmt_big(o.get('q0_rev'))}"),
                      (f"FY growth ({o.get('y0_end') or ''})", pct(o.get("y0_growth"), 1)),
                      (f"Next FY growth ({o.get('y1_end') or ''})", pct(o.get("y1_growth"), 1)),
                      ("FY EPS est. change 30d / 90d", f"{pct(rev30, 1)} / " + pct((o['y0_eps'] / o['y0_eps_90d_ago'] - 1) if o.get('y0_eps') and o.get('y0_eps_90d_ago') else None, 1)),
                      ("Analyst target vs price", f"{pct(up, 1)} ({o.get('analysts') or '?'} analysts, {(o.get('rating') or '—').replace('_', ' ')})")]
            mine = [p for p in plans if p["ticker"] == t]
            open_p = sorted([p for p in mine if p["status"] not in ("achieved", "cancelled")], key=lambda p: target_key(p["target"]))
            done = [p for p in mine if p["status"] in ("achieved", "cancelled")][-3:]
            fl = [f for f in filings if f["ticker"] == t][:3]
            b.append(f"<div class=card><b>{E(comps[t]['name'])}</b> <span class=meta>{E(t)}</span>"
                     + ("<div class=kv>" + "".join(f"<span>{E(k)}</span><span>{E(v)}</span>" for k, v in kv) + "</div>" if kv else "")
                     + ("<h3>Plans</h3><ul class=plain>" + "".join(
                         f"<li><span class=st>{E(p['target'])}</span>{E(p['plan'])} <a class=meta href='{E(p['source_url'])}' target=_blank rel=noopener>src</a>"
                         + (" <span class='st delayed'>" + E(p['status'].replace('_', ' ')) + "</span>" if p['status'] not in ('announced', 'on_track') else "")
                         + "</li>" for p in open_p) + "</ul>" if open_p else "")
                     + ("<h3>Recently done / dropped</h3><ul class=plain>" + "".join(
                         f"<li><span class='st {p['status']}'>{E(p['status'])}</span>{E(p['plan'])}</li>" for p in done) + "</ul>" if done else "")
                     + ("<h3>Latest filings</h3><ul class=plain>" + "".join(
                         f"<li><a href='{E(f['url'])}' target=_blank rel=noopener>{E(f['form'])}</a> {E(f['description'][:90])} <span class=meta>{f['filed']}</span></li>" for f in fl) + "</ul>" if fl else "")
                     + ("<h3>Latest news</h3><ul class=plain>" + "".join(
                         f"<li><a href='{E(a['url'])}' target=_blank rel=noopener>{E(a['title'])}</a> <span class=meta>{E(a['source'])}</span></li>"
                         for a in recent.get(t, [])[:3]) + "</ul>" if recent.get(t) else "")
                     + "</div>")
        b.append("</div>")
    b.append("<p class=foot>Estimates: Yahoo analyst consensus. Plans are extracted by Claude from company filings and news, each linked to its source; "
             "'company-stated' means the company or a filing said it, 'reported' means media/sources did. Not investment advice.</p>")
    return page("Companies & Plans", "".join(b), active="companies.html")


def write_index() -> None:
    files = sorted(REPORTS.glob("20*-*.html"), reverse=True)
    groups = {"daily": [], "weekly": [], "monthly": [], "yearly": []}
    for f in files:
        if "crypto" in f.stem:
            continue
        for k in groups:
            if f.stem.endswith(k):
                groups[k].append(f.name)
    b = ["<h1>Market Pulse</h1><p class=sub>Commodity indices first · metals & mining · AI · self-driving & autonomy</p>",
         "<div class=card><a href='live.html'><b>Live news →</b></a> updated all day from 60+ specialist outlets, Google News and SEC filings.<br>"
         "<a href='companies.html'><b>Companies & plans →</b></a> expected earnings, estimates and each company's planned milestones by quarter.<br>"
         "<a href='earnings.html'><b>Earnings season →</b></a> results vs estimates, share reactions, upcoming reports.<br>"
         "<a href='latest-magnets_daily.html'><b>Magnets & Rare Earths →</b></a> daily news, monthly review and the growth watchlist "
         "(<a href='latest-magnets_monthly.html'>monthly</a>).<br>"
         "<a href='latest-cyber_daily.html'><b>Cybersecurity & Breaches →</b></a> hacks, breaches, threat actors, security testing "
         "and the security-stock watchlist (<a href='latest-cyber_weekly.html'>weekly</a>).<br>"
         "<a href='latest-quantum_weekly.html'><b>Quantum & Post-Quantum →</b></a> quantum advances, quantum-safe security and "
         "the watchlist (<a href='latest-quantum_monthly.html'>monthly</a>).<br>"
         "<a href='latest-banks_daily.html'><b>Bank Collapses & Breaches →</b></a> failures, runs, rescues, breaches and "
         "enforcement at banks and money managers with $5B+ (<a href='latest-banks_weekly.html'>weekly</a>).<br>"
         "<a href='latest-bank-tiers.html'><b>Bank Ownership & Tiers →</b></a> the G-SIB list, the tier system from Europe to the "
         "US, every US bank with $5B+ and who owns them (monthly reference).</div>"]
    for k, names in groups.items():
        b.append(f"<h2>{k.title()}</h2>" + ("<ol class=news>" + "".join(f"<li><a href='{n}'>{n[:10]}</a></li>" for n in names[:60]) + "</ol>"
                                            if names else "<p class=sub>None yet.</p>"))
    (REPORTS / "index.html").write_text(page("Market Pulse Reports", "".join(b), active="index.html"), encoding="utf-8")
