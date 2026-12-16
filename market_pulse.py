"""Market Pulse: live news + daily / weekly / monthly / yearly briefs on commodities, metals, AI and autonomy,
plus a company outlook & plans tracker.

Usage:
  python market_pulse.py collect                       # gather news + filings into the archive, rebuild live page
  python market_pulse.py daily|weekly|monthly|yearly [--no-ai] [--no-open]
  python market_pulse.py scheduled                     # weekdays daily; Sat weekly; 1st monthly; Jan 1 yearly; + earnings
  python market_pulse.py earnings [--no-ai]            # rebuild the earnings-season tracker now
  python market_pulse.py crypto daily|weekly [--no-ai] # crypto-gaming section report (own folder)
  python market_pulse.py taketwo daily|weekly [--no-ai] # Take-Two & GTA VI section report (own folder)
  python market_pulse.py frontier weekly|monthly [--no-ai] # Frontier Innovation 2027-2030 section (own folder)
  python market_pulse.py magnets daily|monthly [--no-ai]   # Magnets & Rare Earths section + growth watchlist (own folder)
  python market_pulse.py cyber daily|weekly [--no-ai]      # Cybersecurity & Breaches section + growth watchlist (own folder)
  python market_pulse.py quantum weekly|monthly [--no-ai]  # Quantum Computing & Post-Quantum section + growth watchlist
  python market_pulse.py banks daily|weekly [--no-ai]      # Bank Collapses & Breaches section (own folder, emailed)
  python market_pulse.py banktiers                         # Bank Ownership & Tiers reference report (own folder, not emailed)
  python market_pulse.py publish-app                       # rebuild the app data and push the app to GitHub Pages now
  python market_pulse.py backfill-plans [section]      # seed the plans ledger from 90 days of news (one section or all)
  python market_pulse.py backfill-deals [section ...]  # seed the partnerships/mergers tracker from 90 days of news
  python market_pulse.py email [--dry-run|--test] [--force]  # weekly email digest (scheduled Mondays)
  python market_pulse.py refresh                       # re-compose the rolling documents + PDFs now

Rolling PDFs: one current document per period (and per earnings quarter) in config "pdf_dir", refreshed with live
updates by every collect run; when a new period starts the previous PDF moves to <pdf_dir>/Archive/<Kind>/.

Sources: 60+ specialist RSS feeds, Google News, SEC EDGAR, Yahoo Finance (prices + analyst consensus). No API keys.
Analysis: Claude Code (`claude -p`) writes the brief and maintains the company plans ledger from cited sources.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import os
import shutil
import sys
import time

from pulse import REPORTS, ROOT, db, docs, earnings
from pulse.deals import deal_filings, deal_type, split
from pulse.analysis import (compute_metrics, rank_stories, update_plans, write_brief, write_crypto_gaming_brief,
                            write_take_two_brief, write_frontier_brief, write_magnets_brief,
                            write_cyber_brief, write_quantum_brief, write_banks_brief)
from pulse.render import render_companies, render_live, render_report, write_index
from pulse.sources import (Matcher, companies, fetch_filings, fetch_gnews, fetch_live_quotes, fetch_niche, fetch_outlook,
                           fetch_quote)
from pulse.util import iso, log, utcnow

PERIODS = {  # trading days, google news window, label
    "daily": (1, "1d", "Daily"),
    "weekly": (5, "7d", "Weekly"),
    "monthly": (21, "30d", "Monthly"),
    "yearly": (252, "1y", "Yearly"),
}
WINDOW_DAYS = {"weekly": 7, "monthly": 31, "yearly": 366}


def load_cfg() -> dict:
    return json.loads((ROOT / "config.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------ collect (runs every 30 min)
def collect(cfg: dict, con, force_all: bool = False, refresh_docs: bool = True) -> None:
    try:                                     # top-500 / 501-1,000 coin lists for the Crypto section (every 6 hours)
        from pulse import cryptomarket
        cryptomarket.refresh()
    except Exception as e:  # noqa: BLE001
        log(f"crypto lists failed: {e}")
    matcher = Matcher(cfg)
    t0 = time.time()
    n_niche = db.add_articles(con, fetch_niche(cfg, matcher))
    now = utcnow()
    n_g = n_f = 0
    last_g = db.get_state(con, "last_gnews")
    if force_all or not last_g or (now - dt.datetime.fromisoformat(last_g)).total_seconds() > 50 * 60:
        n_g = db.add_articles(con, fetch_gnews(cfg, matcher, "1d"))
        db.set_state(con, "last_gnews", now.isoformat())
        db.set_state(con, "last_gnews_fast", now.isoformat())
    else:                                    # Important news (US + global markets): its Google News searches every run (~15 min)
        last_f = db.get_state(con, "last_gnews_fast")
        if not last_f or (now - dt.datetime.fromisoformat(last_f)).total_seconds() > 13 * 60:
            fast = [t["id"] for t in cfg["themes"] if t.get("fast_news")]
            if fast:
                n_g = db.add_articles(con, fetch_gnews(cfg, matcher, "1d", themes=fast))
                db.set_state(con, "last_gnews_fast", now.isoformat())
    last_t = db.get_state(con, "last_gnews_tape")      # header tickers: a 2-hour Google News search each every run (~15 min)
    if cfg.get("tape_news_queries") and (force_all or not last_t or (now - dt.datetime.fromisoformat(last_t)).total_seconds() > 10 * 60):
        try:
            from pulse.sources import fetch_gnews_queries
            n_t = db.add_articles(con, fetch_gnews_queries(cfg["tape_news_queries"], matcher, "2h"))
            n_g += n_t
            db.set_state(con, "last_gnews_tape", now.isoformat())
        except Exception as e:  # noqa: BLE001
            log(f"header news searches failed: {e}")
    last_s = db.get_state(con, "last_sec")
    if force_all or not last_s or (now - dt.datetime.fromisoformat(last_s)).total_seconds() > 50 * 60:
        n_f = db.add_filings(con, fetch_filings(cfg))
        db.set_state(con, "last_sec", now.isoformat())
    log(f"collect: +{n_niche} niche, +{n_g} google news, +{n_f} filings ({time.time() - t0:.0f}s)")
    build_live(cfg, con)
    if refresh_docs:
        refresh_documents(cfg, con)
        build_app_feed(cfg, con)
    try:                                     # Hearings tab: economic calendar, hearings, live video (pulse/hearings.py)
        from pulse import hearings
        hearings.run()
    except Exception as e:  # noqa: BLE001
        log(f"hearings failed: {e}")
    try:                                     # a clean daily copy of the databases into the Drive folder (pulse/db.py)
        db.backup_daily(con)
    except Exception as e:  # noqa: BLE001
        log(f"db backup failed: {e}")


def build_app_feed(cfg: dict, con) -> None:
    """Refresh the Market Pulse app's data file (app/data/feed.json); never let it break a run."""
    try:
        from pulse import app_feed
        app_feed.build(cfg, con)
    except Exception as e:  # noqa: BLE001
        log(f"app feed failed: {e}")
        return
    try:                                     # keep the 5-year price history fresh: the 30 stalest assets per run
        from pulse import history
        if history.run(limit=30):
            history.export()
    except Exception as e:  # noqa: BLE001
        log(f"price history failed: {e}")
    from pulse import publish_app
    try:                                     # Wickline soundtrack: new beats/songs from the Drive folder (pulse/music.py)
        from pulse import music
        music.sync(cfg, max_new=int(cfg.get("music_per_run", 25)))
        from pulse import mlcharts                   # Moneyline chart archive: weekly, adds new real candles (pulse/mlcharts.py)
        mlcharts.run(cfg)
    except Exception as e:  # noqa: BLE001
        log(f"music: sync failed: {e}")
    if publish_app.publish(cfg, con):        # push the app + fresh data to GitHub Pages (throttled; never raises)
        from pulse import cloud              # then keep the cloud engine on the same code
        h = cloud.code_hash()
        if db.get_state(con, "engine_code_hash") != h and cloud.sync_engine(cfg):
            db.set_state(con, "engine_code_hash", h)
    from pulse import publish_moneyline          # Moneyline's own app (teapoop0001/moneyline): pushed when the game changed
    publish_moneyline.publish()


def refresh_documents(cfg: dict, con, force_pdf: bool = False) -> None:
    for step, fn in (("documents", lambda: (docs.adopt_existing(con), docs.refresh(cfg, con, force_pdf=force_pdf))),
                     ("earnings", lambda: earnings.build(cfg, con, use_ai=False, force=force_pdf)),
                     ("pages", lambda: publish_pages(cfg, con, force_pdf))):
        try:
            fn()
        except Exception as e:  # noqa: BLE001  (never let a document problem stop news collection)
            import traceback
            log(f"{step} refresh failed: {e}\n{traceback.format_exc()}")


def latest_outlook(con) -> dict:
    return {r["ticker"]: json.loads(r["data"]) for r in con.execute(
        "SELECT ticker, data FROM outlook o WHERE date = (SELECT max(date) FROM outlook WHERE ticker = o.ticker)")}


def publish_pages(cfg: dict, con, force: bool = False) -> None:
    """Live News (one PDF per day), Companies & Plans (one per month, plus one per week in a subfolder)."""
    today = dt.date.today()
    build_companies(cfg, con, latest_outlook(con))
    key = con.execute("SELECT count(*), max(updated) FROM plans").fetchone()
    odate = con.execute("SELECT max(date) FROM outlook").fetchone()[0]
    docs.publish_page(cfg, con, "Companies & Plans", f"Companies & Plans - {today:%B %Y}", REPORTS / "companies.html",
                      f"{tuple(key)}|{odate}", min_interval=30 * 60, force=force)
    monday = today - dt.timedelta(days=today.weekday())
    docs.publish_page(cfg, con, "Companies & Plans", f"Companies & Plans - week of {monday:%b %d, %Y}", REPORTS / "companies.html",
                      f"{tuple(key)}|{odate}", min_interval=30 * 60, force=force,
                      subdir="Companies & Plans - Weekly", state_key="Companies & Plans Weekly")
    if (REPORTS / "live-print.html").exists():
        n = con.execute("SELECT count(*) FROM articles").fetchone()[0]
        docs.publish_page(cfg, con, "Live News", f"Live News - {today:%a %b %d, %Y}", REPORTS / "live-print.html",
                          str(n), min_interval=55 * 60, force=force)


def build_live(cfg: dict, con) -> None:
    since = iso(utcnow() - dt.timedelta(hours=24))
    rows = db.articles_since(con, since)
    ranked = rank_stories(rows, cfg, 1.0)
    stream = sorted(ranked, key=lambda s: s["published"] or utcnow(), reverse=True)
    fil = [dict(r) for r in con.execute("SELECT * FROM filings WHERE filed >= ? ORDER BY filed DESC",
                                        ((dt.date.today() - dt.timedelta(days=3)).isoformat(),))]
    names = {t["id"]: t["name"].split(" (")[0] for t in cfg["themes"]}
    # keep the top list balanced: at most 6 per theme, commodities allowed 10
    top, per = [], {}
    for s in ranked:
        cap = 10 if s["theme"] == "commodities" else 6
        if per.get(s["theme"], 0) < cap:
            top.append(s)
            per[s["theme"]] = per.get(s["theme"], 0) + 1
        if len(top) >= 30:
            break
    REPORTS.mkdir(exist_ok=True)
    now = dt.datetime.now()
    (REPORTS / "live.html").write_text(render_live(top, stream, fil, names, now), encoding="utf-8")
    # print version for the PDF: same page, stream capped so the PDF stays readable
    (REPORTS / "live-print.html").write_text(render_live(top, stream[:200], fil, names, now), encoding="utf-8")


# ------------------------------------------------------------ outlook + companies page
def refresh_outlook(cfg: dict, con) -> dict:
    comps = companies(cfg)
    today = dt.date.today().isoformat()
    have = {r["ticker"]: json.loads(r["data"]) for r in con.execute("SELECT ticker, data FROM outlook WHERE date=?", (today,))}
    missing = [t for t in comps if t not in have]
    if missing:
        for t, o in fetch_outlook(missing).items():
            if o and not o.get("error"):
                con.execute("INSERT OR REPLACE INTO outlook VALUES(?,?,?)", (t, today, json.dumps(o)))
                have[t] = o
        con.commit()
    return have


def build_companies(cfg: dict, con, outlook: dict) -> None:
    comps = companies(cfg)
    plans = [dict(r) for r in con.execute("SELECT * FROM plans ORDER BY id")]
    fil = [dict(r) for r in con.execute("SELECT * FROM filings ORDER BY filed DESC LIMIT 600")]
    recent: dict = {}
    for a in con.execute("SELECT url,title,source,tickers FROM articles WHERE tickers != '' ORDER BY published DESC LIMIT 3000"):
        for t in a["tickers"].split(","):
            if len(recent.setdefault(t, [])) < 3:
                recent[t].append(dict(a))
    names = {t["id"]: t["name"] for t in cfg["themes"]}
    (REPORTS / "companies.html").write_text(
        render_companies(comps, outlook, plans, fil, recent, names, dt.datetime.now()), encoding="utf-8")


# ------------------------------------------------------------ period reports
def run(period: str, use_ai: bool = True, open_browser: bool = True, section: str = "main"):
    full_cfg = load_cfg()
    con = db.connect()
    n, gwin, label = PERIODS[period]
    sec = docs.SECTIONS[section]
    if sec["label"]:
        label = f"{sec['label']} {label}"
    key = docs.doc_key(period, section)
    run_at = dt.datetime.now()
    log(f"=== {key} report start")

    collect(full_cfg, con, force_all=True, refresh_docs=False)
    cfg = docs.section_cfg(full_cfg, section)  # only this section's themes from here on

    # window for this report
    if period == "daily":
        last = db.get_state(con, "last_daily" if section == "main" else f"last_daily_{section}")
        start = dt.datetime.fromisoformat(last) if last else utcnow() - dt.timedelta(days=1)
        start = max(min(start, utcnow() - dt.timedelta(hours=20)), utcnow() - dt.timedelta(days=4))
    else:
        start = utcnow() - dt.timedelta(days=WINDOW_DAYS[period])
    start_iso = iso(start)

    # prices
    jobs = [(t["id"], g["name"], s, nm) for t in cfg["themes"] for g in t["groups"] for s, nm in g["symbols"].items()]
    with cf.ThreadPoolExecutor(12) as ex:
        quotes = list(ex.map(lambda j: (j, fetch_quote(j[2], j[3])), jobs))
    failed = [j[2] for j, q in quotes if not q["ok"]]

    # company plans ledger (from everything fetched since the last extraction)
    comps = companies(cfg)
    plan_only = {t for th in cfg["themes"] for t in th.get("plan_tickers", [])}
    plan_comps = {t: c for t, c in comps.items() if not plan_only or t in plan_only}
    if use_ai and cfg.get("claude_plans", True):
        pkey = "plans_since" if section == "main" else f"plans_since_{section}"
        since = db.get_state(con, pkey) or iso(utcnow() - dt.timedelta(days=3))
        stamp = iso(utcnow())
        res = update_plans(con, cfg, plan_comps, since) if plan_comps else {"new": 0, "updated": 0}
        log(f"plans: {res}")
        if not res.get("error"):
            db.set_state(con, pkey, stamp)

    outlook = refresh_outlook(cfg, con)
    matcher = Matcher(cfg)
    extra = fetch_gnews(cfg, matcher, gwin) if period != "daily" else []

    themes_out = []
    for t in cfg["themes"]:
        groups_out = [{"name": g["name"], "metrics": [compute_metrics(q, n, cfg["move_rules"]) for j, q in quotes
                                                       if q["ok"] and j[0] == t["id"] and j[1] == g["name"]]}
                      for g in t["groups"]]
        items = db.articles_since(con, start_iso, t["id"]) + [a for a in extra if a["theme"] == t["id"]]
        for other in t.get("borrow_themes", []):   # stories stored under another theme that also fit this one
            items += [a for a in db.articles_since(con, start_iso, other)
                      if matcher.relevant(t["id"], f"{a['title']} {a.get('summary') or ''}")]
        stories = rank_stories(items, cfg, max(1.0, (utcnow() - start).total_seconds() / 86400))
        themes_out.append({"id": t["id"], "name": t["name"], "focus": t["focus"], "groups_out": groups_out,
                           "metrics": [m for g in groups_out for m in g["metrics"]], "stories": stories})
        log(f"{t['id']}: {len(themes_out[-1]['metrics'])} prices, {len(stories)} stories")

    outlook_by_theme: dict = {}
    for tk, c in comps.items():
        outlook_by_theme.setdefault(c["theme"], []).append({"ticker": tk, "name": c["name"], "o": outlook.get(tk)})
    plans_all = [dict(r) for r in con.execute("SELECT * FROM plans")]
    changed_ids = {r["plan_id"] for r in con.execute("SELECT plan_id FROM plan_events WHERE date >= ?", (start_iso,))}
    plans_changed = [p for p in plans_all if p["id"] in changed_ids]
    plans_open = [p for p in plans_all if p["status"] not in ("achieved", "cancelled")]
    filings = [dict(r) for r in con.execute("SELECT ticker,form,filed,description,url FROM filings WHERE filed >= ? "
                                            "ORDER BY filed DESC", (start.date().isoformat(),)) if r["ticker"] in comps]
    all_stories = sorted((s for t in themes_out for s in t["stories"]), key=lambda s: s["score"], reverse=True)
    deals, talks = split(all_stories)
    deal_fils = deal_filings(filings)

    def _ctx(s):
        return {"title": s["title"], "source": s["source"], "outlets": s["coverage"], "tickers": s.get("tickers"),
                "type": deal_type(s["title"]), "rumor": bool(s.get("rumor")),
                "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""}
    deals_ctx = {"deal": [_ctx(s) for s in deals[:45]], "talk": [_ctx(s) for s in talks[:30]],
                 "deal_filings": deal_fils[:25]}

    # running log: every deal / deal-talk headline on record for this section (kept forever in the archive)
    running_log, extra_html = [], ""
    if section == "take_two":
        theme_ids = [t["id"] for t in cfg["themes"]]
        hist = [dict(r) for r in con.execute(
            "SELECT * FROM articles WHERE theme IN (%s) ORDER BY published DESC" % ",".join("?" * len(theme_ids)), theme_ids)]
        h_deals, h_talks = split(rank_stories(hist, cfg, 365))
        log_items = sorted([(s, "deal") for s in h_deals] + [(s, "talk") for s in h_talks],
                           key=lambda x: x[0].get("published") or utcnow(), reverse=True)
        running_log = [{**_ctx(s), "kind": k} for s, k in log_items]
        extra_html = render_running_log(log_items)
    timeline = []
    if section == "frontier":
        timeline, extra_html = catalyst_timeline(con, comps)
    watch = []
    if section == "magnets":
        from pulse import watchlist
        watch, extra_html = watchlist.build(con, themes_out[0], plans_open)
    elif section == "cyber":
        from pulse import watchlist
        watch, extra_html = watchlist.build(con, themes_out[0], plans_open, label="cybersecurity",
                                            skip_groups=("Cybersecurity ETFs",))
    elif section == "quantum":
        from pulse import watchlist
        watch, extra_html = watchlist.build(con, themes_out[0], plans_open, label="quantum and post-quantum",
                                            skip_groups=("Big-tech quantum programs", "Quantum ETF"))
    bank_fail, bank_stress, bank_money = [], [], {}
    if section == "banks":
        from pulse import banks
        try:
            bank_fail = banks.failures()
        except Exception as e:  # noqa: BLE001
            log(f"banks: FDIC failures unavailable: {e}")
        bank_stress, s_html = banks.stress_html(themes_out[0]["metrics"])
        extra_html = s_html + banks.failures_html(bank_fail)
        try:
            from pulse import bankmoney
            bank_money = bankmoney.get()
            extra_html = bankmoney.html(bank_money) + extra_html
            bank_money = bankmoney.brief_ctx(bank_money)
        except Exception as e:  # noqa: BLE001
            log(f"banks: money tracker unavailable: {e}")
    if section != "take_two":   # take_two keeps its own all-time running deal log
        from pulse import tracker
        t_ctx, t_html = tracker.build(con, cfg, matcher, section)
        extra_html += t_html
        deals_ctx["tracker_90d"] = t_ctx[:60]   # partnerships / M&A / contracts / funding on record, for the brief

    brief = None
    if use_ai and cfg.get("claude_brief", True):
        o_rows = []
        for tk, c in comps.items():
            o = outlook.get(tk) or {}
            if o:
                o_rows.append({"ticker": tk, "name": c["name"], **{k: o.get(k) for k in (
                    "earnings_date", "q0_end", "q0_eps", "q0_rev", "y0_growth", "y1_growth", "y0_eps", "y0_eps_30d_ago",
                    "y0_eps_90d_ago", "target_mean", "price", "rating")}})
        ctx = {"changed": [{k: p[k] for k in ("ticker", "plan", "target", "status", "basis")} for p in plans_changed],
               "open_by_target": [{k: p[k] for k in ("ticker", "plan", "target", "status")} for p in plans_open][:120]}
        if section == "crypto_market":
            from pulse import cryptomarket
            from pulse.analysis import write_crypto_market_brief
            brief = write_crypto_market_brief(label, period, themes_out, deals_ctx, cryptomarket.brief_ctx(), ctx, cfg)
        elif section == "crypto_gaming":
            brief = write_crypto_gaming_brief(label, period, themes_out, deals_ctx, ctx, filings, cfg)
        elif section == "frontier":
            brief = write_frontier_brief(label, period, themes_out, deals_ctx, timeline, ctx, o_rows, filings, cfg)
        elif section == "magnets":
            brief = write_magnets_brief(label, period, themes_out, deals_ctx, watch[:15], ctx, filings, cfg)
        elif section == "cyber":
            brief = write_cyber_brief(label, period, themes_out, deals_ctx, watch[:15], ctx, filings, cfg)
        elif section == "quantum":
            brief = write_quantum_brief(label, period, themes_out, deals_ctx, watch[:15], ctx, filings, cfg)
        elif section == "banks":
            brief = write_banks_brief(label, period, themes_out, deals_ctx, bank_fail, bank_stress, ctx, filings, cfg,
                                      money=bank_money)
        elif section == "take_two":
            brief = write_take_two_brief(label, period, themes_out, deals_ctx, running_log, ctx, o_rows, filings, cfg)
        else:
            brief = write_brief(label, period, themes_out, o_rows, ctx, filings, cfg, deals_ctx)

    names = {tk: c["name"] for tk, c in comps.items()}
    REPORTS.mkdir(exist_ok=True)
    stem = f"{run_at:%Y-%m-%d}-{key.replace('_', '-')}"
    out = REPORTS / f"{stem}.html"
    sub = {"crypto_market": "the top 500 coins · markets, regulation, hacks, exchanges, stablecoins, deals · niche + major sources",
           "crypto_gaming": "gaming companies x crypto projects · tokens, chains, partnerships · niche + major sources",
           "take_two": "Take-Two Interactive & Grand Theft Auto VI · expansion, deals, collaborations · gaming + business press",
           "frontier": "AI-driven frontier tech with 2027-2030 milestones · freight autonomy, deep-sea robotics, robots, space, nuclear, quantum, AI bio",
           "magnets": "permanent-magnet supply chain · magnet makers, rare-earth miners & processors, policy · growth watchlist",
           "cyber": "breaches & hacks · threat actors & zero-days · government security testing · security stocks · growth watchlist",
           "quantum": "quantum computing advances · post-quantum & quantum-safe security · deals & programs · growth watchlist",
           "banks": "failures, runs, rescues, breaches & enforcement · banks and money managers with $5B+ · FDIC failures · stress watch"
           }.get(section, "commodities first · niche + major sources + SEC filings")
    out.write_text(render_report(period, label, run_at, themes_out, brief, failed, outlook_by_theme,
                                 plans_changed, plans_open, filings, names, deals, talks, deal_fils,
                                 title=docs.full_title(period, run_at, section), subtitle=sub, extra_html=extra_html),
                   encoding="utf-8")
    if brief:
        (REPORTS / f"{stem}.md").write_text(f"# {label} Market Pulse — {run_at:%Y-%m-%d}\n\n{brief}\n", encoding="utf-8")
    shutil.copyfile(out, REPORTS / f"latest-{key}.html")
    # this report becomes the base of the period's rolling document; prices now are the "since report" reference
    live_q = docs.snapshot_quotes(full_cfg, section)
    docs.register(con, period, run_at, out, {q["symbol"]: q["last"] for q in live_q if q["last"]}, section)
    try:
        docs.refresh(full_cfg, con, [key], force_pdf=True, quotes={section: live_q})
    except Exception as e:  # noqa: BLE001
        log(f"documents refresh failed: {e}")
    build_companies(full_cfg, con, latest_outlook(con))
    write_index()
    build_app_feed(full_cfg, con)   # the new brief shows up in the app right away
    if period == "daily":
        db.set_state(con, "last_daily" if section == "main" else f"last_daily_{section}", utcnow().isoformat())
    log(f"=== {key} done -> {out}")
    if open_browser and sys.platform == "win32":
        os.startfile(out)
    return out


def render_running_log(items) -> str:
    """Every deal / deal-talk headline on record, grouped by month (newest first)."""
    from pulse.render import E, story_li
    if not items:
        return "<h2>Running deal log</h2><p class=sub>No deals on record yet.</p>"
    out, cur = ["<h2>Running deal log</h2><p class=sub>Every deal, collaboration and deal rumour on record for this "
                "section, newest first. DEAL = announced/done, TALK = reported or unconfirmed.</p>"], None
    for s, kind in items[:150]:
        m = s["published"].astimezone().strftime("%B %Y") if s.get("published") else "Undated"
        if m != cur:
            out.append(("</ol>" if cur else "") + f"<h3>{E(m)}</h3><ol class=news>")
            cur = m
        out.append(story_li(s).replace("'>", f"'><span class='pill {kind}'>{kind.upper()}</span>", 1))
    return "".join(out) + "</ol>"


def catalyst_timeline(con, comps: dict) -> tuple[list[dict], str]:
    """Open plans of these companies targeted for 2027-2030, grouped by year (for the brief and the report)."""
    from pulse.render import E, plan_li, target_key
    plans = [dict(r) for r in con.execute("SELECT * FROM plans WHERE status NOT IN ('achieved','cancelled')")]
    plans = [p for p in plans if p["ticker"] in comps and 2027 <= target_key(p["target"])[0] <= 2030]
    plans.sort(key=lambda p: (target_key(p["target"]), p["ticker"]))
    names = {t: c["name"] for t, c in comps.items()}
    out = ["<h2>Catalyst timeline 2027-2030</h2><p class=sub>Milestones tracked companies have stated (or outlets have "
           "reported) for 2027-2030, from the plans ledger. Each links to its source; status updates as news arrives.</p>"]
    if not plans:
        out.append("<p class=sub>No 2027-2030 milestones on record yet.</p>")
    for year in (2027, 2028, 2029, 2030):
        yp = [p for p in plans if target_key(p["target"])[0] == year]
        if yp:
            out.append(f"<h3>{year}</h3><ul class=plain>" + "".join(plan_li(p, names) for p in yp) + "</ul>")
    ctx = [{k: p[k] for k in ("ticker", "plan", "target", "status", "basis", "category")} for p in plans]
    return ctx, "".join(out)


def run_bank_tiers(cfg: dict) -> None:
    """Bank Ownership & Tiers: monthly reference report in its own folder (not part of the email)."""
    from pulse import banks
    banks.us_banks_5b(refresh=True)
    path, title = banks.write_tiers_report(cfg)
    docs.publish(cfg, "Bank Ownership & Tiers", title, path, "Bank Ownership & Tiers")
    write_index()


def backfill_deals(sections: list[str], days: int = 90) -> None:
    """Seed the partnerships / mergers tracker: search Google News over the last `days` for every tracked company's
    partnerships, collaborations, acquisitions, mergers and contracts (3 companies per search), plus each section's own
    deal searches. Only stories that fit the section and read as a deal are stored."""
    import re as _re
    from pulse.deals import classify
    cfg = load_cfg()
    con = db.connect()
    matcher = Matcher(cfg)
    deal_q = _re.compile(r"partner|collab|acqui|merger|contract|funding|joint venture|alliance|MOU", _re.I)
    tmp_themes = []
    for th in cfg["themes"]:
        if th.get("section", "main") not in sections:
            continue
        names = [n.split(" (")[0] for g in th["groups"] for sym, n in g["symbols"].items()
                 if "ETF" not in n and not sym.startswith("^")]
        queries = [q for q in th["news_queries"] if deal_q.search(q)]
        for i in range(0, len(names), 3):
            who = " OR ".join(f'"{n}"' for n in names[i:i + 3])
            queries.append(f"{who} partnership OR collaboration OR acquires OR acquisition OR merger OR contract OR \"joint venture\"")
        tmp_themes.append({**th, "news_queries": queries})
        log(f"backfill deals {th['id']}: {len(queries)} searches")
    items = fetch_gnews({**cfg, "themes": tmp_themes}, matcher, f"{days}d")
    keep = [a for a in items if classify(a["title"]) and matcher.relevant(a["theme"], a["title"])]
    log(f"backfill deals: {len(items)} found, {len(keep)} deal stories kept, {db.add_articles(con, keep)} new")


def backfill_plans(days: int = 90, section: str | None = None) -> None:
    """One-time seed of the plans ledger: search each company's announced plans over the last `days`."""
    import urllib.parse
    from pulse.sources import parse_feed
    from pulse.util import http_get
    cfg = load_cfg()
    if section:
        cfg = docs.section_cfg(cfg, section)
    con = db.connect()
    comps = companies(cfg)
    matcher = Matcher(cfg)
    stamp = iso(utcnow() - dt.timedelta(seconds=5))
    q_words = '(plans OR expects OR "on track" OR launch OR expansion OR guidance OR timeline OR "first production" OR targets)'
    for t, c in comps.items():
        name = c["name"].split(" (")[0]
        url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(f'"{name}" {q_words} when:{days}d')
               + "&hl=en-US&gl=US&ceid=US:en")
        try:
            items = parse_feed(http_get(url))[:25]
        except Exception as e:  # noqa: BLE001
            log(f"backfill news failed for {t}: {e}")
            continue
        for a in items:
            if a["source"] and a["title"].endswith(" - " + a["source"]):
                a["title"] = a["title"][: -len(a["source"]) - 3]
            a.update(summary="", theme=c["theme"], origin="gnews",
                     tickers=sorted(set(matcher.tickers(a["title"])) | {t}))
        db.add_articles(con, items)
        time.sleep(1.5)
    db.add_filings(con, fetch_filings(cfg, days=days))
    for th in cfg["themes"]:
        tick = {t for t, c in comps.items() if c["theme"] == th["id"]}
        if tick:
            log(f"backfill plans {th['id']}: {update_plans(con, cfg, comps, stamp, only=tick)}")
    outlook = refresh_outlook(cfg, con)
    build_companies(cfg, con, outlook)
    write_index()


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    use_ai = "--no-ai" not in argv
    open_b = "--no-open" not in argv
    mode = args[0] if args else "daily"
    try:
        if mode == "collect":
            cfg = load_cfg()
            con = db.connect()
            collect(cfg, con)
            write_index()
            return 0
        if mode == "refresh":
            refresh_documents(load_cfg(), db.connect(), force_pdf=True)
            return 0
        if mode == "email":
            from pulse import mailer
            ok = mailer.send(load_cfg(), db.connect(), dry_run="--dry-run" in argv, force="--force" in argv,
                              test="--test" in argv)
            return 0 if ok else 1
        if mode == "cloud":                      # GitHub Actions: collect + feed into a site checkout (pulse/cloud.py)
            from pulse import cloud
            return cloud.run(args[1] if len(args) > 1 else "site")
        if mode == "sync-engine":                # push the code to the cloud engine repo now
            from pulse import cloud
            return 0 if cloud.sync_engine(load_cfg(), seed_db="--seed" in argv) else 1
        if mode == "institutions":               # every 13F filer's portfolio: python market_pulse.py institutions [force] (pulse/managers.py)
            from pulse import managers
            managers.run(load_cfg(), force="force" in args)
            return 0
        if mode == "publish-app":                # push the app to GitHub Pages now
            from pulse import publish_app
            cfg = load_cfg()
            con = db.connect()
            build_app_feed(cfg, con)
            return 0 if publish_app.publish(cfg, con, force=True) else 1
        if mode == "history":                    # 5-year price history: backfill | refresh N | export (pulse/history.py)
            from pulse import history
            return history.main(args[1:])
        if mode == "splits":                     # stock split history now: python market_pulse.py splits [N] (pulse/splits.py)
            from pulse import splits
            si = json.loads((ROOT / "app" / "data" / "search-index.json").read_text(encoding="utf-8"))
            splits.run([r[0] for r in si.get("stocks") or []], per_run=int(args[1]) if len(args) > 1 else 600, budget_s=3000)
            return 0
        if mode == "music":                      # Wickline soundtrack now: python market_pulse.py music [N] [--no-push] (pulse/music.py)
            from pulse import music
            n = int(args[1]) if len(args) > 1 and args[1].isdigit() else 400
            music.sync(load_cfg(), max_new=n, budget_s=7200, push="--no-push" not in args)
            return 0
        if mode == "about":                      # About / what sets it apart: about sources N | about ai N (pulse/profiles.py)
            from pulse import profiles
            cfg = load_cfg()
            si = json.loads((ROOT / "app" / "data" / "search-index.json").read_text(encoding="utf-8"))
            n = int(args[2]) if len(args) > 2 else 600
            if len(args) > 1 and args[1] == "ai":
                profiles.run_ai(profiles._priority(si), cfg, per_run=n, budget_s=3600)
            else:
                profiles.run_sources([r[0] for r in si.get("stocks") or []], [(r[0], r[1], r[2]) for r in sorted(si.get("coins") or [], key=lambda r: r[6] or 99999)],
                                     per_run=n, coins_per_run=n, budget_s=3000)
            print(profiles.write_shards(), "assets in the About shards")
            return 0
        if mode == "banktiers":
            run_bank_tiers(load_cfg())
            return 0
        if mode in ("crypto", "coins", "taketwo", "frontier", "magnets", "cyber", "quantum", "banks"):
            p = args[1] if len(args) > 1 else ("weekly" if mode in ("frontier", "quantum") else "daily")
            run(p, use_ai, open_b, section={"crypto": "crypto_gaming", "coins": "crypto_market", "taketwo": "take_two", "frontier": "frontier",
                                            "magnets": "magnets", "cyber": "cyber", "quantum": "quantum",
                                            "banks": "banks"}[mode])
            return 0
        if mode == "earnings":
            earnings.build(load_cfg(), db.connect(), use_ai=use_ai, force=True)
            write_index()
            return 0
        if mode == "backfill-deals":
            backfill_deals(args[1:] or ["cyber", "quantum", "magnets", "frontier", "crypto_gaming"])
            return 0
        if mode == "backfill-plans":
            backfill_plans(section=args[1] if len(args) > 1 else None)
            return 0
        if mode == "scheduled":
            today = dt.date.today()
            todo = ["daily"] if today.weekday() < 5 else []
            if today.weekday() == 5:
                todo.append("weekly")
            if today.day == 1:
                todo.append("monthly")
            if today.month == 1 and today.day == 1:
                todo.append("yearly")
            jobs = [(p, "main") for p in todo] + [("daily", "crypto_market"), ("daily", "crypto_gaming"), ("daily", "take_two"), ("daily", "magnets"),
                                                ("daily", "cyber"), ("daily", "banks")]  # every day
            if today.weekday() == 5:
                jobs += [("weekly", "crypto_market"), ("weekly", "crypto_gaming"), ("weekly", "take_two"), ("weekly", "frontier"), ("weekly", "cyber"),
                         ("weekly", "quantum"), ("weekly", "banks")]
            if today.day == 1:
                jobs += [("monthly", "frontier"), ("monthly", "magnets"), ("monthly", "quantum")]
            for i, (p, s) in enumerate(jobs):
                if i:
                    time.sleep(120)  # gentle on Google News between back-to-back reports
                try:
                    run(p, use_ai, open_browser=False, section=s)
                except Exception as e:  # noqa: BLE001  (one failed report must not stop the rest)
                    log(f"{s} {p} failed: {e}")
            try:
                earnings.build(load_cfg(), db.connect(), use_ai=use_ai, force=True)
            except Exception as e:  # noqa: BLE001
                log(f"earnings tracker failed: {e}")
            if today.day == 1:   # Bank Ownership & Tiers: monthly reference report, own folder, not emailed
                try:
                    run_bank_tiers(load_cfg())
                except Exception as e:  # noqa: BLE001
                    log(f"bank tiers report failed: {e}")
            return 0
        if mode not in PERIODS:
            print(__doc__)
            return 2
        run(mode, use_ai, open_b)
        return 0
    except Exception as e:  # noqa: BLE001
        import traceback
        log(f"FAILED {mode}: {e}\n{traceback.format_exc()}")
        raise


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
