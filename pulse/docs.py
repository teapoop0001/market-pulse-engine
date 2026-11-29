"""Rolling documents: one current PDF per period (daily / weekly / monthly / yearly) plus the earnings tracker.

Each period report is written once in full (the "base"). Every collect run re-composes the current document as
  title -> Live updates (everything new since the base) -> full base report
and re-prints the PDF when something changed. When a new report for the period is written, the previous PDF
(with all the updates it accumulated) moves to Archive/<Kind>/ in the PDF folder.
"""
import datetime as dt
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import REPORTS, db
from .analysis import rank_stories
from .deals import deal_filings, split
from .render import CSS, LIVE_MARKER, render_live_section
from .sources import fetch_live_quotes
from .util import iso, log, parse_iso, utcnow

PERIODS = ("daily", "weekly", "monthly", "yearly")
CAPS = {
    "daily":   {"deals": 15, "talks": 10, "plans": 15, "stories": 15, "filings": 20},
    "weekly":  {"deals": 25, "talks": 15, "plans": 25, "stories": 25, "filings": 30},
    "monthly": {"deals": 35, "talks": 20, "plans": 40, "stories": 30, "filings": 40},
    "yearly":  {"deals": 40, "talks": 25, "plans": 50, "stories": 30, "filings": 40},
}
DEFAULT_SNAPSHOT = {
    "BCI": "Bloomberg Commodity (BCI)", "DBC": "Invesco Commodity (DBC)", "GSG": "S&P GSCI (GSG)",
    "CL=F": "WTI crude", "BZ=F": "Brent crude", "NG=F": "Natural gas", "GC=F": "Gold", "SI=F": "Silver",
    "HG=F": "Copper", "^GSPC": "S&P 500", "DX-Y.NYB": "US dollar index", "^TNX": "US 10-yr yield",
}
EDGE_PATHS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
PDF_MIN_INTERVAL = 55 * 60  # re-print at most hourly unless news/deals changed


# ------------------------------------------------------------ naming
def doc_title(period: str, run_at: dt.datetime) -> str:
    d = run_at.date()
    if period == "daily":
        return f"Daily - {d:%a %b %d, %Y}"
    if period == "weekly":
        mon = d - dt.timedelta(days=d.weekday())
        return f"Weekly - week of {mon:%b %d, %Y}"
    if period == "monthly":
        m = d - dt.timedelta(days=5) if d.day <= 3 else d  # run on the 1st covers last month
        return f"Monthly - {m:%B %Y}"
    y = d.year - 1 if (d.month == 1 and d.day <= 7) else d.year
    return f"Yearly - {y}"


def season_of(d: dt.date) -> tuple[str, dt.date, dt.date]:
    q = (d.month - 1) // 3
    start = dt.date(d.year, q * 3 + 1, 1)
    end = dt.date(d.year + (q == 3), (q * 3 + 3) % 12 + 1, 1) - dt.timedelta(days=1)
    return f"Earnings - Q{q + 1} {d.year} ({start:%b}-{end:%b} reports)", start, end


# ------------------------------------------------------------ PDF output
def _lock(name: str):
    path = Path(tempfile.gettempdir()) / f"market_pulse_{name}.lock"
    try:
        if path.exists() and time.time() - path.stat().st_mtime > 20 * 60:
            path.unlink()  # stale
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        return path
    except OSError:
        return None


def print_pdf(html_path: Path, pdf: Path) -> bool:
    edge = next((p for p in EDGE_PATHS if os.path.exists(p)), None)
    if not edge:
        log("pdf: Microsoft Edge not found, skipping PDF export")
        return False
    pdf.parent.mkdir(parents=True, exist_ok=True)
    tmp = pdf.with_suffix(".tmp.pdf")
    profile = tempfile.mkdtemp(prefix="mp_edge_")
    try:
        subprocess.run([edge, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--user-data-dir={profile}",
                        "--run-all-compositor-stages-before-draw", "--virtual-time-budget=10000",
                        "--blink-settings=preferredColorScheme=1",  # light theme on paper
                        f"--print-to-pdf={tmp}", html_path.resolve().as_uri()],
                       timeout=180, check=False, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:  # noqa: BLE001
        log(f"pdf: export failed: {e}")
        return False
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    if not tmp.exists() or tmp.stat().st_size == 0:
        log(f"pdf: Edge produced no file for {html_path.name}")
        return False
    os.replace(tmp, pdf)
    return True


def publish(cfg: dict, kind: str, title: str, html_path: Path, subdir: str = "") -> None:
    """Print to reports/pdf/<title>.pdf and mirror into each PDF folder (optionally a subfolder of it); older
    '<Kind> - ...' PDFs there go to Archive/<Kind>/ inside that same folder."""
    pdf = REPORTS / "pdf" / f"{title}.pdf"
    if not print_pdf(html_path, pdf):
        return
    dirs = cfg.get("pdf_dir") or []
    for dest in ([dirs] if isinstance(dirs, str) else dirs):  # one folder or a list of folders
        dest = (dest or "").strip()
        if not dest:
            continue
        try:
            dest = Path(dest) / subdir if subdir else Path(dest)
            dest.mkdir(parents=True, exist_ok=True)
            prefix = f"{kind} - "
            for old in dest.glob(f"{prefix}*.pdf"):
                if old.name != pdf.name:
                    arch = dest / "Archive" / kind
                    arch.mkdir(parents=True, exist_ok=True)
                    os.replace(old, arch / old.name)
                    log(f"pdf: archived {old.name} in {dest}")
            shutil.copyfile(pdf, dest / pdf.name)
        except Exception as e:  # noqa: BLE001
            log(f"pdf: copy to {dest} failed: {e}")


def publish_page(cfg: dict, con, kind: str, title: str, html_path: Path, key: str, min_interval: int,
                 force: bool = False, subdir: str = "", state_key: str | None = None) -> None:
    """Re-print a standalone page when its content key changed (at most every min_interval), or daily regardless."""
    sk = f"page_{state_key or kind}"
    st = db.get_state(con, sk) or {}
    elapsed = time.time() - (st.get("printed") or 0)
    if force or st.get("title") != title or (key != st.get("key") and elapsed >= min_interval) or elapsed > 24 * 3600:
        publish(cfg, kind, title, html_path, subdir)
        db.set_state(con, sk, {"title": title, "key": key, "printed": time.time()})
        log(f"pages: {title}.pdf")


# ------------------------------------------------------------ sections
# "main" = the commodity / metals / AI / autonomy reports; other sections get their own folder and PDFs.
SECTIONS = {
    "main": {"label": "", "subdir": "", "periods": PERIODS, "snapshot_key": "live_snapshot"},
    "crypto_market": {"label": "Crypto", "subdir": "Crypto", "periods": ("daily", "weekly"),
                      "snapshot_key": "crypto_market_snapshot"},
    "crypto_gaming": {"label": "Crypto Gaming", "subdir": "Crypto Gaming", "periods": ("daily", "weekly"),
                      "snapshot_key": "crypto_gaming_snapshot"},
    "take_two": {"label": "Take-Two & GTA VI", "subdir": "Take-Two & GTA VI", "periods": ("daily", "weekly"),
                 "snapshot_key": "take_two_snapshot"},
    "frontier": {"label": "Frontier Innovation", "subdir": "Frontier Innovation 2027-2030", "periods": ("weekly", "monthly"),
                 "snapshot_key": "frontier_snapshot"},
    "magnets": {"label": "Magnets & Rare Earths", "subdir": "Magnets & Rare Earths", "periods": ("daily", "monthly"),
                "snapshot_key": "magnets_snapshot"},
    "cyber": {"label": "Cybersecurity & Breaches", "subdir": "Cybersecurity & Breaches", "periods": ("daily", "weekly"),
              "snapshot_key": "cyber_snapshot"},
    "quantum": {"label": "Quantum & Post-Quantum", "subdir": "Quantum Computing & Post-Quantum", "periods": ("weekly", "monthly"),
                "snapshot_key": "quantum_snapshot"},
    "banks": {"label": "Bank Collapses & Breaches", "subdir": "Bank Collapses & Breaches", "periods": ("daily", "weekly"),
              "snapshot_key": "banks_snapshot"},
}


def section_cfg(cfg: dict, section: str) -> dict:
    """Config limited to one section's themes."""
    themes = [t for t in cfg["themes"] if t.get("section", "main") == section]
    return {**cfg, "themes": themes}


def doc_key(period: str, section: str = "main") -> str:
    return period if section == "main" else f"{section}_{period}"


def doc_kind(period: str, section: str = "main") -> str:
    lab = SECTIONS[section]["label"]
    return f"{lab} {period.title()}" if lab else period.title()


def full_title(period: str, run_at: dt.datetime, section: str = "main") -> str:
    lab = SECTIONS[section]["label"]
    return f"{lab} {doc_title(period, run_at)}" if lab else doc_title(period, run_at)


def all_doc_keys() -> list[tuple[str, str, str]]:
    return [(doc_key(p, s), p, s) for s, sec in SECTIONS.items() for p in sec["periods"]]


# ------------------------------------------------------------ period documents
def register(con, period: str, run_at: dt.datetime, base: Path, snapshot: dict, section: str = "main") -> None:
    """Called after a full period report is written: it becomes the base of the current document."""
    db.set_state(con, f"doc_{doc_key(period, section)}", {
        "title": full_title(period, run_at, section), "base": str(base), "period": period, "section": section,
        "since": iso(utcnow()), "snapshot": snapshot, "hash": None, "printed": 0})


def adopt_existing(con) -> None:
    """First run after upgrade: use the newest existing report of each main period as its base."""
    for p in PERIODS:
        if db.get_state(con, f"doc_{p}"):
            continue
        files = sorted(REPORTS.glob(f"20??-??-??-{p}.html"))
        if files:
            f = files[-1]
            run_at = dt.datetime.fromtimestamp(f.stat().st_mtime)
            db.set_state(con, f"doc_{p}", {"title": doc_title(p, run_at), "base": str(f), "period": p, "section": "main",
                                           "since": iso(run_at.astimezone(dt.timezone.utc)), "snapshot": {},
                                           "hash": None, "printed": 0})


def _inject(base_html: str, live: str) -> str:
    base_html = re.sub(r"<style>.*?</style>", lambda m: f"<style>{CSS}</style>", base_html, count=1, flags=re.S)
    if LIVE_MARKER in base_html:
        return base_html.replace(LIVE_MARKER, live, 1)
    m = re.search(r"<p class=sub>.*?</p>", base_html, re.S)  # older reports without the marker
    return base_html[:m.end()] + live + base_html[m.end():] if m else base_html


def snapshot_quotes(cfg: dict, section: str) -> list[dict]:
    syms = cfg.get(SECTIONS[section]["snapshot_key"]) or (DEFAULT_SNAPSHOT if section == "main" else {})
    return fetch_live_quotes(syms) if syms else []


def refresh(cfg: dict, con, keys: list[str] | None = None, force_pdf: bool = False, quotes: dict | None = None) -> None:
    """Re-compose the rolling documents. keys: doc keys (e.g. 'daily', 'crypto_gaming_weekly'); quotes: {section: [...]}."""
    from .sources import companies
    lock = _lock("docs")
    if not lock:
        log("docs: another refresh is running; skipping")
        return
    try:
        quotes = dict(quotes or {})
        for key, period, section in all_doc_keys():
            if keys and key not in keys:
                continue
            st = db.get_state(con, f"doc_{key}")
            if not st or not Path(st["base"]).exists():
                continue
            scfg = section_cfg(cfg, section)
            theme_ids = {t["id"] for t in scfg["themes"]}
            tickers = set(companies(scfg))
            if section not in quotes:
                quotes[section] = snapshot_quotes(cfg, section)
            since = parse_iso(st["since"])
            since_iso = st["since"]
            rows = [r for r in db.articles_since(con, since_iso) if r["theme"] in theme_ids]
            age_days = max(1.0, (utcnow() - since).total_seconds() / 86400)
            ranked = rank_stories(rows, cfg, age_days)
            deals, talks = split(ranked)
            dset = {id(s) for s in deals + talks}
            stories = [s for s in ranked if id(s) not in dset]
            fil = [dict(r) for r in con.execute(
                "SELECT ticker,form,filed,description,url FROM filings WHERE fetched >= ? AND filed >= ? ORDER BY filed DESC",
                (since_iso, (since.astimezone().date() - dt.timedelta(days=1)).isoformat())) if r["ticker"] in tickers]
            dfil = deal_filings(fil)
            events = [dict(r) for r in con.execute(
                "SELECT e.date, e.status, e.note, e.source_url, p.ticker, p.plan FROM plan_events e JOIN plans p ON p.id=e.plan_id "
                "WHERE e.date >= ? ORDER BY e.date DESC", (since_iso,)) if r["ticker"] in tickers]
            caps = CAPS[period]
            live = render_live_section(dt.datetime.now(), since, quotes[section], st.get("snapshot") or {}, deals, talks, dfil,
                                       events, stories, [f for f in fil if f not in dfil], caps)
            content_key = "|".join([s["title"] for s in deals[:caps["deals"]] + talks[:caps["talks"]] + stories[:caps["stories"]]]
                                   + [e["note"] or "" for e in events] + [f["url"] for f in fil])
            h = hashlib.sha1(content_key.encode("utf-8", "ignore")).hexdigest()
            html = _inject(Path(st["base"]).read_text(encoding="utf-8"), live)
            cur = REPORTS / f"latest-{key}.html"
            cur.write_text(html, encoding="utf-8")
            due = force_pdf or h != st.get("hash") or time.time() - (st.get("printed") or 0) > PDF_MIN_INTERVAL
            if due:
                publish(cfg, doc_kind(period, section), st["title"], cur, SECTIONS[section]["subdir"])
                st.update(hash=h, printed=time.time())
                db.set_state(con, f"doc_{key}", st)
                log(f"docs: {key} -> {st['title']}.pdf ({len(deals)} deals, {len(talks)} talks, {len(stories)} stories since report)")
    finally:
        try:
            lock.unlink()
        except OSError:
            pass
