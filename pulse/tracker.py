"""Partnerships, mergers & deals tracker: a rolling record (default 90 days) of every deal-type headline for a section,
sorted into mergers & acquisitions / partnerships & collaborations / contracts & government awards / funding & listings.

Stories come from the section's own themes plus any "borrow_themes" (including the shared "deals" wire of company press
releases and deal news), kept only if they fit the section. DEAL = announced or completed, TALK = reported, in talks or
unconfirmed. The main report also gets "Big deals across the market": $1B+ deals from the deals wire, whatever the sector.
"""
import datetime as dt
import re

from . import db
from .analysis import rank_stories
from .deals import classify, deal_type
from .render import E, story_li
from .util import iso, utcnow

TYPES = [("ma", "Mergers & acquisitions"), ("partner", "Partnerships & collaborations"),
         ("contract", "Contracts & government awards"), ("funding", "Funding, IPOs & listings"), ("other", "Other deals")]
BIG = re.compile(r"(?:\$|€|£|US\$|USD\s?)\s?\d[\d,.]*\s?(?:billion|bn|trillion|tn)\b|\b\d[\d,.]*\s?(?:billion|bn)\s(?:dollars?|euros?|pounds?)\b", re.I)


def _pool(con, cfg: dict, matcher, start_iso: str) -> list[dict]:
    out, seen = [], set()
    for t in cfg["themes"]:
        rows = [dict(a) for a in db.articles_since(con, start_iso, t["id"])]
        for other in t.get("borrow_themes", []):
            rows += [dict(a) for a in db.articles_since(con, start_iso, other)
                     if matcher.relevant(t["id"], f"{a['title']} {a['summary'] or ''}")]
        for a in rows:
            if a["url"] not in seen and classify(a["title"]):
                seen.add(a["url"])
                out.append(a)
    return out


def _render(title: str, sub: str, stories: list[dict], per_type: int) -> str:
    h = [f"<h2>{E(title)}</h2><p class=sub>{E(sub)}</p>"]
    for key, label in TYPES:
        rows = [s for s in stories if s["deal_type"] == key]
        if not rows:
            continue
        rows.sort(key=lambda s: s.get("published") or utcnow(), reverse=True)
        h.append(f"<h3>{E(label)} <span class=sub>({len(rows)})</span></h3><ol class=news>")
        for s in rows[:per_type if key != "other" else min(per_type, 15)]:
            k = s["deal_kind"]
            h.append(story_li(s).replace("'>", f"'><span class='pill {k}'>{k.upper()}</span>", 1))
        h.append("</ol>")
    if len(h) == 1:
        h.append("<p class=sub>No deals on record yet for this window.</p>")
    return "".join(h)


def build(con, cfg: dict, matcher, section: str, days: int = 90, per_type: int = 40) -> tuple[list[dict], str]:
    start = utcnow() - dt.timedelta(days=days)
    stories = rank_stories(_pool(con, cfg, matcher, iso(start)), cfg, days)
    for s in stories:
        s["deal_kind"] = classify(s["title"]) or "deal"
        s["deal_type"] = deal_type(s["title"])
    html = _render("Partnerships, mergers & deals tracker",
                   f"Every partnership, collaboration, merger, acquisition, contract and funding headline for this section over the "
                   f"last {days} days, newest first within each type. DEAL = announced or completed; TALK = reported, in talks or "
                   "unconfirmed. Includes company press releases (PR Newswire M&A and joint-venture wires) and niche outlets.",
                   stories, per_type)
    if section == "main":
        wire = [dict(a) for a in db.articles_since(con, iso(utcnow() - dt.timedelta(days=30)), "deals")]
        big = [s for s in rank_stories([a for a in wire if classify(a["title"]) and BIG.search(a["title"])], cfg, 30)]
        for s in big:
            s["deal_kind"] = classify(s["title"]) or "deal"
            s["deal_type"] = deal_type(s["title"])
        html += _render("Big deals across the market (last 30 days)",
                        "$1 billion+ mergers, acquisitions, partnerships and financings from any sector, from the deals wire.",
                        big, 25)
        stories = stories + big
    ctx = [{"title": s["title"], "link": s.get("link") or s.get("url") or "", "source": s["source"], "outlets": s["coverage"], "kind": s["deal_kind"],
            "type": s["deal_type"], "tickers": s.get("tickers"),
            "date": s["published"].strftime("%Y-%m-%d") if s.get("published") else ""} for s in stories[:80]]
    return ctx, html
