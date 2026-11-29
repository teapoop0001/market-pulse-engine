"""Price metrics, story clustering/ranking, and Claude-written analysis (brief + company plan tracking)."""
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .util import iso, log, parse_iso, utcnow


# ------------------------------------------------------------ prices
def compute_metrics(q: dict, n: int, rules: dict) -> dict:
    rows = q["rows"]
    closes = [r[1] for r in rows]
    vols = [r[2] or 0 for r in rows]
    last = closes[-1]

    def chg(k):
        return (last / closes[-1 - k] - 1) if len(closes) > k else None

    rets = [closes[i] / closes[i - 1] - 1 for i in range(max(1, len(closes) - 121 - n), len(closes) - n)]
    mean = sum(rets) / len(rets) if rets else 0
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)) if len(rets) > 5 else 0
    period_chg = chg(n)
    z = period_chg / (sd * math.sqrt(n)) if sd and period_chg is not None else 0

    year = dt.datetime.fromtimestamp(rows[-1][0]).year
    prior = [c for t, c, _ in rows if dt.datetime.fromtimestamp(t).year < year]
    ytd = last / prior[-1] - 1 if prior else None

    last252 = closes[-252:]
    hi, lo = max(last252), min(last252)
    near = rules["near_52w_pct"] / 100
    window = closes[-n:]
    new_high = max(window) >= hi * (1 - near) and last >= hi * (1 - near)
    new_low = min(window) <= lo * (1 + near) and last <= lo * (1 + near)

    vol_ratio = None
    if not (q["symbol"].endswith("=F") or q["symbol"].startswith("^")) and len(vols) > n + 20:
        base = sum(vols[-n - 20:-n]) / 20
        vol_ratio = (sum(vols[-n:]) / n) / base if base else None

    flags = []
    if abs(z) >= rules["z_score_flag"]:
        flags.append(f"{abs(z):.1f}σ move")
    if new_high:
        flags.append("at 52-wk high")
    if new_low:
        flags.append("at 52-wk low")
    if vol_ratio and vol_ratio >= rules["volume_spike_ratio"]:
        flags.append(f"volume {vol_ratio:.1f}x avg")

    return {
        "symbol": q["symbol"], "name": q["name"], "last": last, "currency": q["currency"],
        "chg_1d": chg(1), "chg_1w": chg(5), "chg_1m": chg(21), "chg_1y": chg(252), "chg_ytd": ytd,
        "chg_period": period_chg, "z": z, "pct_from_52w_high": last / hi - 1, "vol_ratio": vol_ratio, "flags": flags,
        "spark": closes[-max(n * 3, 30):] if n < 100 else closes[-n::3],
    }


# ------------------------------------------------------------ stories
# Fluff: hype with nothing behind it. Dropped everywhere.
FLUFF = re.compile(
    r"\b(could soar|millionaire|100x|10x stock|next nvidia|next tesla|next amazon|buy (?:it )?before|"
    r"stocks? to (?:buy|watch|own)|is it too late|too late to buy|here'?s why|i'?m buying|skyrocket(?:s|ing)?|hidden gem|"
    r"best (?:ai |quantum |robotics |space |nuclear |crypto |gaming )?stocks?|no-brainer|screaming buy|forever stock|"
    r"could make you|life-changing|generational (?:wealth|opportunity)|price prediction|prediction:|should you buy|"
    r"could double|could triple|monster (?:stock|gains)|don'?t miss|act now|wall street is sleeping|secret)\b", re.I)
# Rumour from individuals (leaks, social posts, insiders). Always unverified.
RUMOR_PERSON = re.compile(
    r"\b(rumou?rs?|rumou?red|leakers?|leaked (?:build|footage|images?|video|specs|document|memo|roadmap|plans?|details)|"
    r"leaks? (?:shows?|reveals?|suggests?|points? to|hints? at)|(?:latest|new|major|massive) leak|insider claims|claims on x|"
    r"posted on x|tweet(?:s|ed)?|says on (?:x|twitter|social media|reddit)|teases?|unconfirmed|allegedly|"
    r"according to (?:an? )?(?:insider|leaker|tipster)|tipster|whistleblower claims)\b", re.I)
# Anonymous-source reporting: fine from established outlets, a rumour from anyone else.
RUMOR_REPORTED = re.compile(r"\b(reportedly|sources say|people familiar|according to sources|anonymous sources?)\b", re.I)


def cap_rumors(stories: list[dict], share: float = 0.01) -> list[dict]:
    """Keep rumour items to at most `share` of the list (1% by default: none in lists under 100 stories)."""
    allow = int(len(stories) * share)
    out, n = [], 0
    for s in stories:
        if s.get("rumor"):
            if n >= allow:
                continue
            n += 1
        out.append(s)
    return out


STOP = set("a an the of to in on for and or as at by with from is are be after amid over into new its it this that says".split())


def _words(title: str) -> set:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in STOP and len(w) > 2}


def rank_stories(items: list[dict], cfg: dict, max_age_days: float) -> list[dict]:
    """Cluster duplicates (same story, many outlets), then score: source quality, niche bonus, big-move words,
    coverage, tracked companies, recency. Penalise clickbait, blocked and non-English sources."""
    tier1, tier2 = set(cfg["source_tiers"]["1"]), set(cfg["source_tiers"]["2"])
    niche_names = {f["name"] for f in cfg["feeds"]}
    block = [b.lower() for b in cfg.get("source_blocklist", [])]
    clusters: list[dict] = []
    for s in items:
        s = dict(s)
        if isinstance(s.get("published"), str):
            s["published"] = parse_iso(s["published"])
        if isinstance(s.get("tickers"), str):
            s["tickers"] = [t for t in s["tickers"].split(",") if t]
        s.setdefault("link", s.get("url"))
        w = _words(s["title"])
        for c in clusters:
            inter = len(w & c["words"])
            ratio = inter / max(1, min(len(w), len(c["words"])))
            if ratio >= 0.6 or (inter >= 4 and ratio >= 0.4):
                c["sources"].add(s["source"])
                c["tickers"] = sorted(set(c["tickers"]) | set(s.get("tickers") or []))
                better = (s["source"] in tier1 and c["source"] not in tier1) or (s.get("origin") == "niche" and c.get("origin") != "niche" and c["source"] not in tier1)
                if better:
                    c.update(title=s["title"], source=s["source"], link=s["link"], published=s["published"],
                             summary=s.get("summary", ""), origin=s.get("origin"))
                break
        else:
            clusters.append({**s, "words": w, "sources": {s["source"]}, "tickers": list(s.get("tickers") or [])})

    now = utcnow()
    clusters = [c for c in clusters if not FLUFF.search(c["title"])]
    trusted = tier1 | tier2 | niche_names
    for c in clusters:
        c["coverage"] = len(c["sources"])
        c["rumor"] = bool(RUMOR_PERSON.search(c["title"]) or
                          (RUMOR_REPORTED.search(c["title"]) and c["source"] not in trusted and c.get("origin") != "niche"))
        t = c["title"].lower()
        src = c["source"]
        sc = sum(wt for kw, wt in cfg["big_move_keywords"].items() if re.search(r"\b" + re.escape(kw) + r"\b", t))
        if src in tier1:
            sc += 4
        elif src in niche_names or c.get("origin") == "niche":
            sc += 3  # specialist outlets: often first and most specific
        elif src in tier2:
            sc += 2
        elif any(b in src.lower() for b in block):
            sc -= 8
        else:
            sc -= 1
        if sum(ord(ch) > 127 for ch in c["title"] + src) > 5:
            sc -= 6
        sc += 1.5 * min(3, len(c["tickers"]))
        sc += 2.5 * math.log2(c["coverage"])
        if c.get("published"):
            age = (now - c["published"]).total_seconds() / 86400
            sc += max(0.0, 2 * (1 - age / max_age_days))
        if re.search(r"\b(should you|is it time|top \d+|\d+ stocks|buy now|prediction|price prediction|sponsored)\b", t):
            sc -= 5
        if c["rumor"]:
            sc -= 8  # unverified claims rank far below reporting
        c["score"] = sc
    clusters.sort(key=lambda c: c["score"], reverse=True)
    # source diversity: each further story from the same outlet ranks a little lower, so one prolific site can't crowd out the rest
    seen: dict = {}
    for c in clusters:
        k = seen.get(c["source"], 0)
        c["score"] -= 1.5 * k
        seen[c["source"]] = k + 1
    clusters.sort(key=lambda c: c["score"], reverse=True)
    return cap_rumors(clusters, cfg.get("rumor_share", 0.01))


# ------------------------------------------------------------ Claude
def find_claude() -> str | None:
    p = shutil.which("claude")
    if p:
        return p
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages"
    hits = sorted(base.glob("Anthropic.ClaudeCode*/claude.exe")) if base.exists() else []
    return str(hits[0]) if hits else None


def ask_claude(prompt: str, timeout: int) -> str | None:
    exe = find_claude()
    if not exe:
        log("claude not found; skipping AI step")
        return None
    prompt = RUMOR_RULE + prompt
    try:
        r = subprocess.run([exe, "-p", "--output-format", "text"], input=prompt, capture_output=True, text=True,
                           encoding="utf-8", timeout=timeout, cwd=tempfile.gettempdir(),
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = (r.stdout or "").strip()
        if r.returncode != 0 or not out:
            log(f"claude failed rc={r.returncode}: {(r.stderr or out)[:300]}")
            return None
        return out
    except Exception as e:  # noqa: BLE001
        log(f"claude error: {e}")
        return None


RUMOR_RULE = (
    "SOURCE-WEIGHT RULE: items with \"rumor\": true are unverified claims by individuals (leaks, social posts, tipsters, "
    "unnamed insiders outside established outlets). Give them under 1% weight: at most ONE short mention in the whole "
    "output, labelled 'Unverified:', and never use them as the basis for a conclusion, a tracked plan, or a speculation.\n\n")


PLAN_STATUSES = {"announced", "on_track", "delayed", "achieved", "cancelled", "expanded", "scaled_back"}


def update_plans(con, cfg: dict, comps: dict, since_iso: str, only: set | None = None) -> dict:
    """Ask Claude to extract forward-looking company plans/milestones from new company-tagged stories and filings,
    and to update the status of plans already tracked. Every entry must cite one of the given source URLs."""
    arts = [dict(r) for r in con.execute(
        "SELECT url,title,source,published,summary,tickers FROM articles WHERE fetched >= ? AND tickers != '' "
        "ORDER BY (origin = 'niche') DESC, published DESC", (since_iso,))]
    fils = [dict(r) for r in con.execute(
        "SELECT ticker,form,filed,description,url FROM filings WHERE fetched >= ?", (since_iso,))]
    if only:
        arts = [a for a in arts if set(a["tickers"].split(",")) & only]
        fils = [f for f in fils if f["ticker"] in only]
        comps = {t: c for t, c in comps.items() if t in only}
    if not arts and not fils:
        return {"new": 0, "updated": 0}
    arts = arts[:220]
    open_plans = [dict(r) for r in con.execute(
        "SELECT id,ticker,plan,target,status FROM plans WHERE status NOT IN ('achieved','cancelled')")]
    touched = {t for a in arts for t in a["tickers"].split(",")} | {f["ticker"] for f in fils}
    open_plans = [p for p in open_plans if p["ticker"] in touched]
    allowed_urls = {a["url"] for a in arts} | {f["url"] for f in fils}

    items = [{"src": a["source"], "date": (a["published"] or "")[:10], "tickers": a["tickers"], "title": a["title"],
              "text": (a["summary"] or "")[:280], "url": a["url"]} for a in arts]
    items += [{"src": "SEC filing", "date": f["filed"], "tickers": f["ticker"], "title": f"{f['form']}: {f['description']}",
               "url": f["url"]} for f in fils]
    names = {t: c["name"] for t, c in comps.items()}
    today = dt.date.today()
    prompt = f"""Today is {today:%Y-%m-%d}. You maintain a ledger of FORWARD-LOOKING company plans for an investor:
product launches, city/market expansions, production ramps, capacity/capex projects, mine development, regulatory
approvals sought, partnerships starting, guidance targets, M&A expected to close, and similar dated milestones.

Tracked companies: {json.dumps(names)}

From the NEW ITEMS below:
1. "new": plans/milestones a tracked company has (or is credibly reported to have) for the FUTURE. Skip past results,
   stock-price commentary, analyst opinions, and anything already in OPEN PLANS.
2. "updates": status changes to OPEN PLANS supported by a new item (e.g. delayed, achieved, expanded, cancelled).

Rules: use only facts in the items; never guess dates. "target" is the stated timing normalised to one of:
"Q1 2027", "H2 2026", "2027", "by end of 2026", or "unspecified". "basis" is "company-stated" (company, filing,
executive) or "reported" (media/sources). Each entry must copy its source "url" exactly from the items.
Keep "plan" to one specific sentence (who/what/where/how much). Be selective: only material plans.

Return ONLY JSON, no prose:
{{"new":[{{"ticker":"","plan":"","target":"","category":"launch|expansion|production|capex|regulatory|partnership|M&A|guidance|other","basis":"","url":""}}],
 "updates":[{{"id":0,"status":"on_track|delayed|achieved|cancelled|expanded|scaled_back","note":"","url":""}}]}}

OPEN PLANS: {json.dumps(open_plans)}

NEW ITEMS: {json.dumps(items)}
"""
    out = ask_claude(prompt, cfg.get("claude_timeout_sec", 400))
    if not out:
        return {"new": 0, "updated": 0, "error": True}
    m = re.search(r"\{.*\}", out, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        log("plans: could not parse Claude JSON")
        return {"new": 0, "updated": 0, "error": True}

    now = iso(utcnow())
    n_new = n_upd = 0
    for p in data.get("new", []):
        if p.get("ticker") not in comps or p.get("url") not in allowed_urls or not p.get("plan"):
            continue
        dup = con.execute("SELECT 1 FROM plans WHERE ticker=? AND lower(plan)=lower(?)", (p["ticker"], p["plan"])).fetchone()
        if dup:
            continue
        cur = con.execute(
            "INSERT INTO plans(ticker,plan,target,category,basis,status,first_seen,updated,source_url,evidence) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (p["ticker"], p["plan"][:300], p.get("target") or "unspecified", p.get("category", "other"),
             p.get("basis", "reported"), "announced", now, now, p["url"], ""))
        con.execute("INSERT INTO plan_events VALUES(?,?,?,?,?)", (cur.lastrowid, now, "announced", "first seen", p["url"]))
        n_new += 1
    open_ids = {p["id"] for p in open_plans}
    for u in data.get("updates", []):
        if u.get("id") not in open_ids or u.get("status") not in PLAN_STATUSES or u.get("url") not in allowed_urls:
            continue
        con.execute("UPDATE plans SET status=?, updated=? WHERE id=?", (u["status"], now, u["id"]))
        con.execute("INSERT INTO plan_events VALUES(?,?,?,?,?)", (u["id"], now, u["status"], u.get("note", "")[:300], u["url"]))
        n_upd += 1
    con.commit()
    return {"new": n_new, "updated": n_upd}


def write_brief(period_label: str, period: str, themes_out: list[dict], outlook_rows: list[dict], plans_ctx: dict,
                filings: list[dict], cfg: dict, deals_ctx: dict | None = None) -> str | None:
    def pctv(v):
        return None if v is None else round(v * 100, 2)

    compact = []
    for t in themes_out:
        compact.append({
            "theme": t["name"], "focus": t["focus"],
            "moves": [{"symbol": m["symbol"], "name": m["name"], "last": round(m["last"], 4),
                       "chg_period": pctv(m["chg_period"]), "chg_1m": pctv(m["chg_1m"]), "chg_ytd": pctv(m["chg_ytd"]),
                       "pct_from_52w_high": pctv(m["pct_from_52w_high"]), "z": round(m["z"], 2), "flags": m["flags"]}
                      for m in t["metrics"]],
            "top_stories": [{"title": s["title"], "source": s["source"], "outlets": s["coverage"],
                             "niche": s.get("origin") == "niche", "rumor": bool(s.get("rumor")),
                             "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""}
                            for s in t["stories"][:16]],
        })
    horizon = {"daily": "session", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise markets analyst writing the {period_label.upper()} Market Pulse brief for {dt.date.today():%A, %B %d, %Y}.
MAIN focus: commodity indices and commodities. MEDIUM focus: the AI space, and major ("monumental") developments at
self-driving/robotaxi companies, metals & mining companies, and other autonomous services (robots, drones, air taxis).
Sources include specialist/niche outlets (marked niche) that often carry details the big outlets miss: use them.

RULES
- Use ONLY the data below. Never invent prices, numbers, events, dates or causes. If no item explains a move, say the
  driver is unclear. Percent fields are already percents; chg_period = change over this {horizon}; z = move size vs
  the asset's normal volatility (|z| >= 2 is unusual).
- Concise and specific: numbers, tickers, named companies, cite the outlet in parentheses. No hype, no advice.
- Do not use any tools. Output GitHub-flavored Markdown only, with exactly these sections:

## Bottom line
3-5 bullets, commodities first.
## Commodities
Broad indices, then energy, metals, ags, with the macro backdrop (dollar, yields). Biggest movers + reported driver.
## Metals & mining companies
## AI
## Self-driving & autonomy
(Robotaxis plus robots/drones/air taxis.)
## Deals & agreements
Deals announced or completed this {horizon} (M&A, partnerships, offtake/supply contracts, investments, IPOs,
financings), from DEALS kind=deal and deal-related SEC FILINGS: who, what, size if stated, why it matters; cite the
outlet. Group by theme, commodities/metals first. If none, say so in one line.
## Deal speculation
Two clearly separated parts:
**Reported talks (unconfirmed):** deals outlets say are being discussed, weighed or nearing (DEALS kind=talk), each
cited, worded as reported (e.g. "X is reportedly weighing...").
**Possible next moves (speculation):** 2-4 deals that could plausibly come next. Start each bullet with
"Speculation:" and name the specific item it rests on (a stated plan, a capacity or supply gap, a rival's deal, a
strategic review, a regulatory push). Never present speculation as fact, never invent talks, no advice.
## Company plans & expectations
What tracked companies plan next and when (use PLANS), notable status changes, upcoming earnings and analyst
expectations (use OUTLOOK: EPS/revenue estimates, growth, estimate revisions), and material SEC filings.
## Watch next {horizon}
2-4 concrete, dated items to watch.

Medium-focus sections: monumental items only; if nothing notable, one line saying so.

DEALS (headlines detected as deals or deal talk this {horizon}): {json.dumps(deals_ctx or {}, default=str)}
MARKET DATA: {json.dumps(compact, default=str)}
OUTLOOK (analyst consensus per company): {json.dumps(outlook_rows, default=str)}
PLANS (tracked ledger; 'changed' = new or status change this {horizon}): {json.dumps(plans_ctx, default=str)}
SEC FILINGS this {horizon}: {json.dumps(filings[:60], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_crypto_gaming_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict,
                              plans_ctx: dict, filings: list[dict], cfg: dict) -> str | None:
    def pctv(v):
        return None if v is None else round(v * 100, 2)

    t = themes_out[0]
    data = {
        "moves": [{"symbol": m["symbol"], "name": m["name"], "last": m["last"], "chg_period": pctv(m["chg_period"]),
                   "chg_1m": pctv(m["chg_1m"]), "chg_ytd": pctv(m["chg_ytd"]), "pct_from_52w_high": pctv(m["pct_from_52w_high"]),
                   "z": round(m["z"], 2), "flags": m["flags"]} for m in t["metrics"]],
        "stories": [{"title": s["title"], "source": s["source"], "outlets": s["coverage"], "niche": s.get("origin") == "niche", "rumor": bool(s.get("rumor")),
                     "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""} for s in t["stories"][:60]],
    }
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering CRYPTO GAMING: listed and private gaming companies tied to crypto
projects (tokens, chains, NFTs, wallets, stablecoins), the gaming tokens/chains themselves, and partnerships between
crypto projects and gaming companies. Write the {period_label.upper()} brief for {dt.date.today():%A, %B %d, %Y}.

RULES
- Use ONLY the data below. Never invent prices, numbers, deals, talks, dates or causes; if no item explains a move,
  say the driver is unclear. Percent fields are already percents; chg_period = change over this {horizon}; z = move
  size vs normal volatility (|z| >= 2 is unusual). Crypto trades 24/7.
- Concise and specific: numbers, tickers/tokens, named companies and projects, cite the outlet in parentheses.
- No hype, no advice. Do not use any tools. GitHub-flavored Markdown only, exactly these sections:

## Bottom line
3-5 bullets.
## Market
Gaming tokens and chains vs BTC/ETH/SOL, then the listed gaming stocks; biggest movers + reported driver.
## Gaming companies' crypto moves
By company (publishers/studios/platforms): blockchain, token, NFT, wallet or stablecoin initiatives, launches,
pull-backs. Note when a big publisher is retreating from crypto too.
## Partnerships & deals
Announced or completed crypto x gaming partnerships, integrations, investments, acquisitions, funding rounds, token
launches tied to games. Who, what, size if stated; cite.
## Potential partnerships
Two clearly separated parts:
**Reported talks (unconfirmed):** partnerships/deals outlets say are being discussed or explored (DEALS kind=talk), cited.
**Possible pairings (speculation):** 3-5 plausible crypto x gaming partnerships that could come next. Start each with
"Speculation:", name both sides, and name the specific item it rests on (a chain courting publishers, a publisher's
stated Web3 plan, a grant program, a rival's deal, an existing smaller collaboration). Never present as fact; no advice.
## Watch next {horizon}
2-4 concrete, dated items (launches, token events, earnings, votes) from the data.

DEALS (headlines detected as deals or deal talk): {json.dumps(deals_ctx, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
COMPANY PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS: {json.dumps(filings[:30], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_take_two_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, running_log: list[dict],
                         plans_ctx: dict, outlook_rows: list[dict], filings: list[dict], cfg: dict) -> str | None:
    def pctv(v):
        return None if v is None else round(v * 100, 2)

    t = themes_out[0]
    data = {
        "moves": [{"symbol": m["symbol"], "name": m["name"], "last": m["last"], "chg_period": pctv(m["chg_period"]),
                   "chg_1m": pctv(m["chg_1m"]), "chg_ytd": pctv(m["chg_ytd"]), "pct_from_52w_high": pctv(m["pct_from_52w_high"]),
                   "z": round(m["z"], 2), "flags": m["flags"]} for m in t["metrics"]],
        "stories": [{"title": s["title"], "source": s["source"], "outlets": s["coverage"], "niche": s.get("origin") == "niche", "rumor": bool(s.get("rumor")),
                     "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""} for s in t["stories"][:70]],
    }
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering TAKE-TWO INTERACTIVE (TTWO; Rockstar Games, 2K, Zynga) with a focus on
GRAND THEFT AUTO VI: how it is expanding and every deal around it. Write the {period_label.upper()} brief for
{dt.date.today():%A, %B %d, %Y}.

RULES
- Use ONLY the data below. Never invent sales figures, partners, deals, dates or quotes. If something is only rumoured,
  say so and cite who reported it. If no item explains a share move, say the driver is unclear. Percent fields are
  already percents; chg_period = change over this {horizon}; z = move size vs normal volatility (|z| >= 2 is unusual).
- Concise and specific: numbers, named companies/brands, cite the outlet in parentheses. Ignore gameplay tips/guides.
- No hype, no advice. Do not use any tools. GitHub-flavored Markdown only, exactly these sections:

## Bottom line
3-5 bullets.
## GTA VI performance
Sales, player numbers, revenue, records, reviews/reception that matter commercially, platform/regional performance.
## Expansion plans
GTA Online / multiplayer, DLC and updates, new platforms (PC, Switch), new regions, subscriptions (GTA+), film/TV,
merchandise, esports, anything Take-Two or Rockstar said about what comes next; flag company-stated vs reported.
## Deals & collaborations
Announced or completed: brand partnerships (restaurants, food & drink, apparel, cars, music, tech), in-game brand
integrations, licensing/merch, platform and distribution deals, crypto/Web3/NFT/stablecoin items, M&A and investments.
Who, what, size if stated; cite. If none this {horizon}, say so.
## Potential deals
Two clearly separated parts:
**Reported talks & rumours (unconfirmed):** each cited, worded as reported.
**Possible deals (speculation):** 3-5 plausible partnerships/deals that could come next (brands, restaurants,
platforms, media, crypto, acquisitions). Start each with "Speculation:", name both sides, and name the specific item
it rests on (an existing tie-in, a rival franchise's deal, a stated plan, a reported approach). Never present as fact.
## Take-Two corporate
Share price move, earnings/guidance and analyst expectations (OUTLOOK), other franchises (2K, Zynga), filings, plans.
## Watch next {horizon}
2-4 concrete, dated items from the data.

DEALS THIS {horizon.upper()} (detected deals and deal talk): {json.dumps(deals_ctx, default=str)}
RUNNING DEAL LOG (all deal/talk headlines on record, newest first): {json.dumps(running_log[:80], default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
OUTLOOK (analyst consensus): {json.dumps(outlook_rows, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS: {json.dumps(filings[:30], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_frontier_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, timeline: list[dict],
                         plans_ctx: dict, outlook_rows: list[dict], filings: list[dict], cfg: dict) -> str | None:
    def pctv(v):
        return None if v is None else round(v * 100, 2)

    t = themes_out[0]
    data = {
        "moves": [{"symbol": m["symbol"], "name": m["name"], "last": m["last"], "chg_period": pctv(m["chg_period"]),
                   "chg_1m": pctv(m["chg_1m"]), "chg_ytd": pctv(m["chg_ytd"]), "pct_from_52w_high": pctv(m["pct_from_52w_high"]),
                   "z": round(m["z"], 2), "flags": m["flags"]} for m in t["metrics"]],
        "groups": {g["name"]: [m["symbol"] for m in g["metrics"]] for g in t["groups_out"]},
        "stories": [{"title": s["title"], "source": s["source"], "outlets": s["coverage"], "niche": s.get("origin") == "niche", "rumor": bool(s.get("rumor")),
                     "tickers": s.get("tickers"), "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""}
                    for s in t["stories"][:80]],
    }
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering FRONTIER INNOVATION: AI-driven companies building technologies whose
big commercial milestones land in 2027-2030 - autonomous trucking/freight (e.g. Aurora, Kodiak), deep-sea mining and
ocean robotics (e.g. The Metals Company, Odyssey Marine, Kraken Robotics, Impossible Metals), humanoid and
general-purpose robots, space and satellite AI, small modular / micro nuclear reactors powering AI, quantum computing,
and AI-driven drug discovery. Write the {period_label.upper()} brief for {dt.date.today():%A, %B %d, %Y}.

RULES
- Use ONLY the data below. Never invent dates, milestones, contracts, funding or numbers. Say whether a milestone is
  company-stated or reported. If no item explains a share move, say the driver is unclear. Percent fields are already
  percents; chg_period = change over this {horizon}; z = move size vs normal volatility (|z| >= 2 is unusual).
- Concise and specific: tickers, named companies (public or private), numbers, cite the outlet in parentheses.
- No hype, no buy/sell advice. Do not use any tools. GitHub-flavored Markdown only, exactly these sections:

## Bottom line
3-5 bullets.
## Biggest developments
By area (skip areas with nothing): autonomous freight; deep-sea mining & ocean robotics; humanoid robots; space;
nuclear for AI; quantum; AI biotech.
## Catalyst timeline 2027-2030
From TIMELINE and news: what each company says or is reported to deliver, grouped by year (2027, 2028, 2029, 2030):
commercial launches, first production, regulatory approvals/permits, contracts, capacity, IPOs. Note slips or delays.
## Deals & partnerships
Announced contracts, partnerships, funding rounds, acquisitions, government awards; who, what, size; cite.
## Potential plays (speculation)
3-6 bullets, each starting with "Speculation:", on what could become significant 2027-2030: a milestone that would
re-rate a company, a private leader that could IPO or be acquired, a likely partnership, a regulatory decision. Name
the specific item each rests on and the key risk. Never present as fact; no buy/sell advice.
## Risks & setbacks
Delays, regulation (e.g. ISA / US permits for seabed mining, NRC for reactors, FMCSA/state rules for driverless
trucks), funding and dilution, accidents, competition.
## Watch next {horizon}
2-4 concrete, dated items from the data.

DEALS (detected deals and deal talk this {horizon}): {json.dumps(deals_ctx, default=str)}
TIMELINE (tracked plans with 2027-2030 targets): {json.dumps(timeline, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
OUTLOOK (analyst consensus): {json.dumps(outlook_rows, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS: {json.dumps(filings[:40], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_magnets_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, watchlist: list[dict],
                        plans_ctx: dict, filings: list[dict], cfg: dict) -> str | None:
    def pctv(v):
        return None if v is None else round(v * 100, 2)

    t = themes_out[0]
    data = {
        "moves": [{"symbol": m["symbol"], "name": m["name"], "last": m["last"], "chg_period": pctv(m["chg_period"]),
                   "chg_1m": pctv(m["chg_1m"]), "chg_ytd": pctv(m["chg_ytd"]), "pct_from_52w_high": pctv(m["pct_from_52w_high"]),
                   "z": round(m["z"], 2), "flags": m["flags"]} for m in t["metrics"]],
        "groups": {g["name"]: [m["symbol"] for m in g["metrics"]] for g in t["groups_out"]},
        "stories": [{"title": s["title"], "source": s["source"], "outlets": s["coverage"], "niche": s.get("origin") == "niche",
                     "rumor": bool(s.get("rumor")), "tickers": s.get("tickers"),
                     "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""} for s in t["stories"][:80]],
    }
    wl = [{k: (pctv(r[k]) if k in ("fwd_growth", "upside", "revisions", "ttm_growth", "chg_1m", "chg_ytd") else r[k])
           for k in ("symbol", "name", "score", "fwd_growth", "upside", "revisions", "ttm_growth", "chg_1m", "chg_ytd", "analysts",
                     "rating", "earnings_date", "catalysts", "flags")} for r in watchlist]
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering the PERMANENT-MAGNET SUPPLY CHAIN: rare-earth magnet makers (MP Materials,
USA Rare Earth, Neo Performance, JL Mag, Ningbo Yunsheng, TDK, Shin-Etsu, private: Vulcan Elements, Niron Magnetics,
Noveon, VAC/eVAC, Arnold), rare-earth miners and processors (Lynas, Iluka, Arafura, Energy Fuels, China Northern Rare
Earth, Aclara, Ucore, NioCorp...), superconducting magnets (American Superconductor), and the policy drivers (China export
controls, US Defense/Energy Department deals, price floors, tariffs, offtakes with automakers and defense). Write the
{period_label.upper()} brief for {dt.date.today():%A, %B %d, %Y}.

RULES
- Use ONLY the data below. Never invent contracts, prices, capacities, dates or numbers. Say whether something is
  company-stated or reported. If no item explains a share move, say the driver is unclear. Percent fields are already
  percents; chg_period = change over this {horizon}; z = move size vs normal volatility (|z| >= 2 is unusual).
- Concise and specific: tickers, named companies, numbers, cite the outlet in parentheses.
- No hype. Not investment advice: never say buy/sell; describe what the data shows. Do not use any tools.
- GitHub-flavored Markdown only, exactly these sections:

## Bottom line
3-5 bullets.
## Biggest developments
Magnet plants & production; mining & processing; policy & trade (export controls, government deals, tariffs, price
floors); customers & offtakes (EVs, wind, defense, robots, electronics). Skip parts with nothing.
## Deals & contracts
Announced offtakes, government awards/loans/equity, partnerships, M&A, financings: who, what, size; cite.
## Growth watchlist
From WATCHLIST (already ranked by the screen): the 3-5 names whose data points to the strongest growth setup. For each:
the numbers that put it there (forward revenue growth, target upside, estimate revisions, trend, tracked plans) plus any
news that supports or undercuts it, and its main risk (use the flags: loss-making, thin coverage, under $1, growth from a
small base). Then one line on any name that ranks high on price alone but weak on fundamentals. End with: "Screen,
not advice - research before investing."
## Potential catalysts (speculation)
2-4 bullets, each starting with "Speculation:", naming the specific item it rests on and the key risk.
## Watch next {horizon}
2-4 concrete, dated items from the data (earnings dates, plant start-ups, policy deadlines).

WATCHLIST: {json.dumps(wl, default=str)}
DEALS (detected deals and deal talk this {horizon}): {json.dumps(deals_ctx, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS: {json.dumps(filings[:30], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def _section_payload(themes_out: list[dict], watchlist: list[dict], n_stories: int = 90) -> tuple[dict, list[dict]]:
    """Market + news data and the growth watchlist in the compact form the section briefs send to Claude."""
    def pctv(v):
        return None if v is None else round(v * 100, 2)

    t = themes_out[0]
    data = {
        "moves": [{"symbol": m["symbol"], "name": m["name"], "last": m["last"], "chg_period": pctv(m["chg_period"]),
                   "chg_1m": pctv(m["chg_1m"]), "chg_ytd": pctv(m["chg_ytd"]), "pct_from_52w_high": pctv(m["pct_from_52w_high"]),
                   "z": round(m["z"], 2), "flags": m["flags"]} for m in t["metrics"]],
        "groups": {g["name"]: [m["symbol"] for m in g["metrics"]] for g in t["groups_out"]},
        "stories": [{"title": s["title"], "source": s["source"], "outlets": s["coverage"], "niche": s.get("origin") == "niche",
                     "rumor": bool(s.get("rumor")), "tickers": s.get("tickers"),
                     "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""} for s in t["stories"][:n_stories]],
    }
    wl = [{k: (pctv(r[k]) if k in ("fwd_growth", "upside", "revisions", "ttm_growth", "chg_1m", "chg_ytd") else r[k])
           for k in ("symbol", "name", "score", "fwd_growth", "upside", "revisions", "ttm_growth", "chg_1m", "chg_ytd", "analysts",
                     "rating", "earnings_date", "catalysts", "flags")} for r in watchlist]
    return data, wl


_SECTION_RULES = """RULES
- Use ONLY the data below. Never invent victims, attackers, record counts, contracts, qubit counts, dates or numbers. Say
  whether something is confirmed (by the victim, a regulator or a government agency), reported by an outlet, or only
  CLAIMED (by an attacker, a leak site, or a single unnamed source). If no item explains a share move, say the driver is
  unclear. Percent fields are already percents; chg_period = change over this {horizon}; z = move size vs normal
  volatility (|z| >= 2 is unusual).
- Concise and specific: named institutions, tickers, numbers; cite the outlet in parentheses.
- No hype. Not investment advice: never say buy/sell; describe what the data shows. Do not use any tools.
- Write clean final copy: check every date and number against the data BEFORE writing it, and never leave notes,
  corrections or "see below" remarks to yourself in the text.
- GitHub-flavored Markdown only, exactly these sections:
"""

_WATCHLIST_SECTION = """## Growth watchlist
From WATCHLIST (already ranked by the screen): the 3-5 names whose data points to the strongest growth setup. For each:
the numbers that put it there (forward revenue growth, target upside, estimate revisions, trend, tracked plans) plus any
news that supports or undercuts it, and its main risk (use the flags: loss-making, thin coverage, under $1, growth from a
small base). Then one line on any name that ranks high on price alone but weak on fundamentals. End with: "Screen,
not advice - research before investing."
"""


def write_cyber_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, watchlist: list[dict],
                      plans_ctx: dict, filings: list[dict], cfg: dict) -> str | None:
    data, wl = _section_payload(themes_out, watchlist)
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering CYBERSECURITY AND DATA BREACHES: which institutions were hacked or
breached (banks, payment networks, governments and agencies, hospitals, telecoms, cloud and software providers,
utilities and other critical infrastructure), who is behind attacks (ransomware gangs, nation-state groups), exploited
zero-days, and planned or announced SECURITY TESTING (government cyber exercises such as Cyber Storm, Locked Shields,
Cyber Europe; red-team and penetration tests; bug-bounty programs such as Hack the Pentagon; Pwn2Own; regulator stress
tests) by governments and by the companies that run the world's core systems (Microsoft, Google, Amazon, Cloudflare,
CrowdStrike, SWIFT, Visa/Mastercard, central banks, grid and telecom operators). Also the listed security companies
that gain or lose from all this. Write the {period_label.upper()} brief for {dt.date.today():%A, %B %d, %Y}.

{_SECTION_RULES.format(horizon=horizon)}
## Bottom line
3-5 bullets: the incidents and trends that matter most this {horizon}.
## Breaches & attacks
The most significant incidents, biggest first: victim (institution, sector, country), what happened (ransomware, data
theft, outage, espionage), scale (records, people, systems) if stated, attacker if named, and status in brackets:
[confirmed], [reported] or [claimed - unconfirmed]. Group minor ones into one line per sector.
## Who holds the keys: critical systems & dominant platforms
Incidents, outages, flaws or disclosures at the companies and systems the world depends on (cloud, identity, payments,
telecom, grid, government). Skip if nothing.
## Exploited flaws & threat actors
Zero-days and actively exploited vulnerabilities (vendor, product, CVE if given, who is exploiting them); notable
ransomware and nation-state group activity.
## Security testing, exercises & policy
Announced or planned government/agency/industry security tests, cyber exercises, red-team or bug-bounty programs,
advisories, regulations and deadlines. Mark unconfirmed plans "Unconfirmed:".
## Mergers & acquisitions
Every acquisition, merger, take-private and divestiture involving security companies or hacked institutions: buyer,
target, price if stated, status (announced / completed / in talks - say which). Biggest first; cite.
## Partnerships & collaborations
New partnerships, alliances, integrations, joint ventures and government-industry collaborations (e.g. agencies
teaming with vendors): who, what, why it matters. Cite.
## Contracts, funding & market impact
Government cyber contracts and awards, funding rounds and IPOs; moves in the tracked security stocks and what (if
anything) in the data explains them.
{_WATCHLIST_SECTION}## Leak-site claims & rumors (low weight)
Up to 5 one-line items from leak-site trackers (Ransomware.live) or single-source claims about notable victims, each
starting "Claimed:" with the claimant and outlet. Never treat these as fact. Skip if nothing notable.
## Watch next {horizon}
2-4 concrete, dated items from the data (exercises, disclosure deadlines, earnings dates, patch deadlines).

WATCHLIST: {json.dumps(wl, default=str)}
DEALS (detected deals and deal talk this {horizon}): {json.dumps(deals_ctx, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS (an 8-K item 1.05 is a material cybersecurity incident): {json.dumps(filings[:30], default=str)}
DEALS has this {horizon}'s deal headlines ("deal" = announced/done, "talk" = unconfirmed; "type" = ma / partner /
contract / funding) and "tracker_90d", the last 90 days on record: use it to show whether a deal is new or continues a
pattern (e.g. a company's third partnership this quarter).
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_crypto_market_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, coins: dict,
                              plans_ctx: dict, cfg: dict) -> str | None:
    data, _ = _section_payload(themes_out, [])
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering CRYPTO: the top 500 coins by market cap, the exchanges, stablecoins,
regulators, hacks and the companies and funds tied to crypto. Coins ranked 501-1,000 appear only when something crucial
happened to them (hack, delisting, lawsuit, depeg, collapse, ETF, big deal or big move). Write the {period_label.upper()}
brief for {dt.date.today():%A, %B %d, %Y}.

{_SECTION_RULES.format(horizon=horizon)}
## Bottom line
3-5 bullets: what mattered most in crypto this {horizon}.
## Market moves
Bitcoin, Ether and the majors, then the biggest gainers and losers in the top 500 (from COINS) with the news that
explains them when the data has it. Say plainly when no news explains a move.
## Hacks, exploits & failures
Every hack, exploit, drain, rug pull, depeg, insolvency or exchange outage: who, how much, status [confirmed] /
[reported] / [claimed - unconfirmed]. Biggest first. Skip if nothing.
## Regulation, enforcement & ETFs
SEC, CFTC, DOJ, Treasury/OFAC, state and foreign regulators (MiCA etc.), court rulings, laws (GENIUS / CLARITY Act),
ETF filings, approvals and flows. Cite.
## Exchanges, stablecoins & listings
Exchange news, listings and delistings, stablecoin supply, launches and reserve news.
## Mergers & acquisitions
Every acquisition and merger involving crypto companies, protocols or funds: buyer, target, price if stated, status.
## Partnerships & collaborations
New partnerships, integrations and institutional adoption (banks, payment companies, governments). Cite.
## Funding, treasuries & market impact
Funding rounds, token sales and unlocks, IPOs, corporate crypto treasuries (buys and sells), and moves in crypto stocks.
## Rumors (low weight)
Up to 5 one-line single-source claims, each starting "Unconfirmed:". Skip if nothing notable.
## Watch next {horizon}
2-4 concrete, dated items from the data (rulings, votes, upgrades, unlocks, ETF deadlines, earnings).

COINS (top 20 and the biggest 7-day movers in the top 500): {json.dumps(coins, default=str)}
DEALS (detected deals and deal talk this {horizon}): {json.dumps(deals_ctx, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
DEALS has this {horizon}'s deal headlines ("deal" = announced/done, "talk" = unconfirmed; "type" = ma / partner /
contract / funding) and "tracker_90d", the last 90 days on record: use it to show whether a deal is new or continues a
pattern.
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_quantum_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, watchlist: list[dict],
                        plans_ctx: dict, filings: list[dict], cfg: dict) -> str | None:
    data, wl = _section_payload(themes_out, watchlist)
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise analyst covering QUANTUM COMPUTING and POST-QUANTUM SECURITY. Offense: quantum hardware
and software companies (IonQ, Rigetti, D-Wave, Quantum Computing Inc, Infleqtion, Xanadu; private Quantinuum,
PsiQuantum, Atom Computing, QuEra, Pasqal, IQM...; big-tech programs at IBM, Google, Microsoft, Amazon, NVIDIA,
Honeywell/Quantinuum). Defense: post-quantum cryptography (NIST ML-KEM / ML-DSA / SLH-DSA, migration deadlines from
NSA CNSA 2.0, CISA, EU), quantum key distribution, quantum random number generators, and the companies selling them
(Arqit, SEALSQ, BTQ, Quantum eMotion, 01 Quantum, Thales, PQShield, SandboxAQ). Also Q-Day estimates and
harvest-now-decrypt-later risk. Write the {period_label.upper()} brief for {dt.date.today():%A, %B %d, %Y}.

{_SECTION_RULES.format(horizon=horizon)}
## Bottom line
3-5 bullets.
## Technical advances
Hardware and algorithm milestones: qubit counts, error rates / logical qubits, error correction, roadmap dates hit or
missed, claims of quantum advantage. Say who made the claim and whether it was peer-reviewed or independently checked
if the data says so.
## Quantum security: threat & defense
Post-quantum migration news (standards, government mandates and deadlines, banks/telecoms/cloud/crypto adopting PQC),
QKD and QRNG deployments, any new estimate of when quantum computers could break current encryption.
## Mergers & acquisitions
Acquisitions, mergers, SPAC combinations and IPO-linked deals among quantum and post-quantum companies (and big companies
buying into quantum): buyer, target, price if stated, status (announced / completed / in talks). Cite.
## Partnerships & collaborations
New partnerships, MOUs, joint ventures and research collaborations: quantum firms with each other, with big tech, banks,
telecoms, defense, governments, universities and energy companies. Who, what, and what it could lead to. Cite.
## Contracts, funding & government programs
Contracts and awards (DARPA Quantum Benchmarking Initiative, DOE, NASA, defense, EU / national programs), funding rounds,
valuations: who, what, size; cite.
## Quantum & energy
Quantum computing, sensing or batteries applied to energy (grid optimization, battery and fusion materials, nuclear,
oil & gas and mining sensing), energy companies' quantum programs and partnerships, and the energy needs of quantum
data centers. Skip if nothing in the data.
{_WATCHLIST_SECTION}## Who could gain most by 2030 (speculation)
2-4 bullets, each starting with "Speculation:", naming the company, the specific items in the data it rests on
(roadmap, contract, standard, deadline) and the key risk.
## Watch next {horizon}
2-4 concrete, dated items from the data (roadmap milestones, standards deadlines, earnings dates, conferences).

WATCHLIST: {json.dumps(wl, default=str)}
DEALS (detected deals and deal talk this {horizon}): {json.dumps(deals_ctx, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS: {json.dumps(filings[:30], default=str)}
DEALS has this {horizon}'s deal headlines ("deal" = announced/done, "talk" = unconfirmed; "type" = ma / partner /
contract / funding) and "tracker_90d", the last 90 days on record: use it to show whether a deal is new or continues a
pattern (e.g. a company's third partnership this quarter).
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_banks_brief(period_label: str, period: str, themes_out: list[dict], deals_ctx: dict, failures: list[dict],
                      stress: list[dict], plans_ctx: dict, filings: list[dict], cfg: dict,
                      money: dict | None = None) -> str | None:
    data, _ = _section_payload(themes_out, [])
    horizon = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}[period]
    prompt = f"""You are a precise bank-stability analyst. Scope: banks and money managers with $5 billion or more in
assets, worldwide - the G-SIBs (JPMorgan, Bank of America, Citi, HSBC, BNP, UBS, the big Chinese and Japanese banks...),
US regional and mid-size banks, European banks, and large asset managers / private-credit firms. Focus: COLLAPSES and
BREACHES - failures, bank runs, rescues, emergency funding, deposit flight, big losses and write-downs, capital
shortfalls, downgrades, fraud, cyber breaches and outages, regulator enforcement - plus how the major banks are
operating. Write the {period_label.upper()} brief for {dt.date.today():%A, %B %d, %Y}.

{_SECTION_RULES.format(horizon=horizon)}
## Bottom line
3-5 bullets: what matters most for bank safety this {horizon}.
## Collapses, failures & rescues
Every bank or fund failure, closure, receivership, rescue, forced sale or emergency support in the data: name, country,
size (assets) if stated, what happened, who stepped in, status in brackets [confirmed] / [reported] / [claimed -
unconfirmed]. Use FDIC_FAILURES for US closures (assets in $ thousands) and say if a failure in the news is not yet in the
FDIC records. If nothing failed, say so plainly.
## Stress signals
Deposit outflows, large losses, commercial real estate or private-credit trouble, downgrades, capital raises, short-seller
reports, and unusual share moves (STRESS lists the worst 1-month performers; |z| >= 2 is unusual). Name the bank and the
number. Say when a price move has no news explaining it.
## Breaches, outages & fraud
Cyber attacks, data breaches, outages and fraud at banks, payment firms and money managers: who, what was exposed,
how many customers, status in brackets.
## Regulators & enforcement
Consent orders, fines, enforcement actions, stress-test results, supervisory warnings and rule changes from the Fed,
FDIC, OCC, ECB, Bank of England, FINMA, EBA, FSB and others.
## How the big banks are operating
Earnings, guidance, capital, layoffs, strategy at the G-SIBs and largest regionals - only what is in the data.
## Money moves & balance sheets
From MONEY only: 3-6 bullets on balance sheet items (BSI: US H.8 and euro-area ECB), deposits moving between large and
small banks, reserves / reverse repo / Treasury cash, Fed emergency lending, money-market funds and the Fed's balance
sheet. Give the number, the date and the direction. Then what the big banks and money managers bought and sold in their
latest 13F filings (say which quarter; 13F is a 45-day-old snapshot and includes client accounts).
## Mergers & deals
Bank mergers, acquisitions, branch sales and capital deals (DEALS, incl. "tracker_90d" for the pattern this quarter).
## Watch next {horizon}
2-4 concrete, dated items (earnings, stress-test dates, regulator deadlines, hearings).

FDIC_FAILURES (last 3 years): {json.dumps(failures, default=str)}
STRESS (worst 1-month share moves among tracked banks): {json.dumps(stress, default=str)}
MONEY (Fed H.8/H.4.1, ECB BSI, 13F; dollar values in whole USD, rates in %): {json.dumps(money or {}, default=str)}
DEALS: {json.dumps(deals_ctx, default=str)}
MARKET + NEWS: {json.dumps(data, default=str)}
PLANS (tracked ledger): {json.dumps(plans_ctx, default=str)}
SEC FILINGS (8-K item 1.05 = material cybersecurity incident): {json.dumps(filings[:30], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))


def write_earnings_brief(season: str, reported: list[dict], upcoming: list[dict], headlines: list[dict],
                         cfg: dict) -> str | None:
    prompt = f"""You are a precise equity analyst writing the EARNINGS SEASON tracker for {season}, as of
{dt.date.today():%A, %B %d, %Y}. Companies tracked: commodity producers, metals & mining, AI, self-driving and
autonomy names.

RULES
- Use ONLY the data below. Never invent numbers, guidance, quotes or dates. eps_surprise and move are percents.
  "move" = share price change from the close before the report to the close after it.
- Guidance and commentary may only come from HEADLINES; cite the outlet in parentheses. If unknown, don't guess.
- Concise and specific. No hype, no advice. Do not use any tools. GitHub-flavored Markdown only, exactly:

## Season so far
Beat/miss tally on EPS, the biggest beats and misses with numbers, and how shares reacted.
## Guidance & tone
What companies said about the next quarter/year (raised, cut, reaffirmed), from HEADLINES only.
## By theme
One short bullet each: commodities & metals producers, AI, self-driving & autonomy. Skip a theme with nothing.
## Coming up
The next 3-6 reports by date with the EPS/revenue bar each must clear, and what to watch in each.

REPORTED THIS SEASON: {json.dumps(reported, default=str)}
UPCOMING: {json.dumps(upcoming[:25], default=str)}
HEADLINES (earnings-related, newest first): {json.dumps(headlines[:120], default=str)}
"""
    return ask_claude(prompt, cfg.get("claude_timeout_sec", 400))
