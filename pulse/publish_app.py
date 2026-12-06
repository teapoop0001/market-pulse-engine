"""Publishes the Market Pulse app (app/ + its data files) to GitHub Pages so phones can open it anywhere.

Config (config.json):  "app_site": {"enabled": true, "repo": "teapoop0001/market-pulse"}
Site: https://<owner>.github.io/<repo>/   (public: the app and news data only, nothing personal)

Called after every app-feed build (every collect run, ~30 minutes) and throttled to one push per 12 minutes. Each push
is a single fresh commit force-pushed over the last one, so the repo never piles up hundreds of old data snapshots.
Git uses the GitHub CLI's stored login (gh auth setup-git).
"""
import base64
import datetime as dt
import hashlib
import re
import shutil
import subprocess
import time

from . import DATA, ROOT, db
from .util import log

SITE = DATA / "app-site"
APP = ROOT / "app"
FILES = ["index.html", "app.css", "app.js", "sw.js", "manifest.webmanifest", "icon.svg", "bg-candles.svg", "icon-180.png", "icon-192.png",
         "icon-512.png", "data/feed.json", "data/invest.json", "data/search-index.json", "data/prices.json", "data/coinhold.json", "data/hearings.json",
         "data/news-index.json"]
MIN_INTERVAL = 12 * 60


def _git(*args, cwd=SITE, timeout=180):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def _sync_version() -> None:
    """app.js carries the same version string as sw.js; the open app compares the two and reloads itself on a new one."""
    sw = (APP / "sw.js").read_text(encoding="utf-8")
    m = re.search(r'VERSION = "([^"]+)"', sw)
    js_path = APP / "app.js"
    js = js_path.read_text(encoding="utf-8")
    if m and f'APP_VERSION = "{m.group(1)}"' not in js:
        js2 = re.sub(r'APP_VERSION = "[^"]*"', f'APP_VERSION = "{m.group(1)}"', js, count=1)
        if js2 != js:
            js_path.write_text(js2, encoding="utf-8", newline="")
            log(f"app site: app version set to {m.group(1)}")


def _sync_csp() -> None:
    """index.html's security policy only lets the page's own scripts run: app.js plus its inline scripts, listed by
    fingerprint. Editing an inline script changes its fingerprint, so the list is refreshed here before every publish."""
    p = APP / "index.html"
    raw = p.read_bytes().decode("utf-8")
    CR, LF = chr(13), chr(10)
    bodies = re.findall(r"<script>(.*?)</script>", raw, re.S)
    variants = []                                   # both line-ending forms: the cloud copy of the file uses LF, the PC CRLF
    for body in bodies:
        lf = body.replace(CR + LF, LF)
        for v in (lf, lf.replace(LF, CR + LF)):
            h = "'sha256-" + base64.b64encode(hashlib.sha256(v.encode("utf-8")).digest()).decode() + "'"
            if h not in variants:
                variants.append(h)
    hashes = " ".join(variants)
    new = re.sub(r"script-src 'self'[^;]*;", f"script-src 'self' {hashes};", raw, count=1)
    if new != raw:
        p.write_bytes(new.encode("utf-8"))
        log("app site: script fingerprints refreshed in the security policy")


def publish(cfg: dict, con, force: bool = False) -> bool:
    site = cfg.get("app_site") or {}
    if not site.get("enabled") or not site.get("repo"):
        return False
    last = db.get_state(con, "app_published_at") or 0
    if not force and time.time() - last < MIN_INTERVAL:
        return False
    try:
        _sync_version()
        _sync_csp()
        if SITE.exists():
            shutil.rmtree(SITE / ".git", ignore_errors=True)
        (SITE / "data").mkdir(parents=True, exist_ok=True)
        for f in FILES:
            src = APP / f
            if src.exists():
                shutil.copyfile(src, SITE / f)
        if (APP / "data" / "s").exists():                # search detail shards; overwrite in place (Drive can lock folders)
            shutil.copytree(APP / "data" / "s", SITE / "data" / "s", dirs_exist_ok=True)
        if (APP / "data" / "p").exists():                # 5-year price history shards (pulse/history.py)
            shutil.copytree(APP / "data" / "p", SITE / "data" / "p", dirs_exist_ok=True)
        if (APP / "splash").exists():                    # iPhone launch images (packaging/build_ios_splash.py)
            shutil.copytree(APP / "splash", SITE / "splash", dirs_exist_ok=True)
        if (APP / "taxes").exists():                     # the themed tax calculator (packaging/build_taxes.py)
            shutil.copytree(APP / "taxes", SITE / "taxes", dirs_exist_ok=True)
        if (APP / "wickline").exists():                  # Wickline, the trading game (built by Practice Game/build.py)
            shutil.copytree(APP / "wickline", SITE / "wickline", dirs_exist_ok=True)
        if (APP / "data" / "pol").exists():              # politician trade shards (pulse/congress.py)
            shutil.copytree(APP / "data" / "pol", SITE / "data" / "pol", dirs_exist_ok=True)
        if (APP / "data" / "ceo").exists():              # leadership shards (pulse/leaders.py)
            shutil.copytree(APP / "data" / "ceo", SITE / "data" / "ceo", dirs_exist_ok=True)
        if (APP / "data" / "about").exists():            # About / what sets it apart shards (pulse/profiles.py)
            shutil.copytree(APP / "data" / "about", SITE / "data" / "about", dirs_exist_ok=True)
        if (APP / "data" / "h").exists():                # deep holder shards (13F history, insider trades)
            shutil.copytree(APP / "data" / "h", SITE / "data" / "h", dirs_exist_ok=True)
        (SITE / "data" / "search.json").unlink(missing_ok=True)
        (SITE / ".nojekyll").write_text("", encoding="utf-8")
        owner, name = site["repo"].split("/", 1)
        (SITE / "README.md").write_text(
            f"# Market Pulse\n\nLive market, cybersecurity, quantum, banking and deals news, refreshed about every 15 minutes.\n\n"
            f"Open: https://{owner}.github.io/{name}/  (on iPhone: Safari > Share > Add to Home Screen)\n\n"
            f"Apps: Android (MarketPulse.apk) and Windows (MarketPulse-Windows.exe) at "
            f"https://github.com/{owner}/{name}/releases/latest\n\n"
            "A research tool, not investment advice.\n", encoding="utf-8")
        _git("init", "-q", "-b", "main")
        _git("add", "-A")
        _git("-c", f"user.name={owner}", "-c", f"user.email={owner}@users.noreply.github.com",
             "commit", "-q", "-m", f"Market Pulse update {dt.datetime.now():%Y-%m-%d %H:%M}")
        _git("push", "-q", "-f", f"https://github.com/{site['repo']}.git", "main")
        db.set_state(con, "app_published_at", time.time())
        log(f"app site: published to https://{owner}.github.io/{name}/")
        return True
    except Exception as e:  # noqa: BLE001  (publishing must never break a collect or report run)
        log(f"app site: publish failed: {e}")
        return False
