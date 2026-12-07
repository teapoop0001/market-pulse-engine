"""Cloud runs: keeps the public app live around the clock from GitHub Actions, whether or not the home PC is on.

Two halves:
  run(site_dir)   called by the workflow in the public engine repo every 15 minutes: collects news into its own copy of
                  the archive, rebuilds data/feed.json and copies it (plus the app shell) into a checkout of the site
                  repo, which the workflow then pushes to GitHub Pages. Claude briefs, the Invest screen and the search
                  files are written by the home PC; the cloud carries them over from the last published feed, so the
                  app always shows the PC's latest briefs with fresh news around them.
  sync_engine()   called by the home PC after each publish: exports the code (with personal settings removed) to the
                  engine repo when it has changed, so the cloud always runs the same code as the PC.

Engine repo: config "app_site": {"engine_repo": "<owner>/market-pulse-engine"}.
"""
import datetime as dt
import gzip
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from . import DATA, DBDIR, ROOT
from .util import log

ENGINE = DATA / "engine-repo"
APP_SHELL = ["index.html", "app.css", "app.js", "sw.js", "manifest.webmanifest", "icon.svg", "bg-candles.svg", "icon-180.png", "icon-192.png",
             "icon-512.png"]
SEED_DATA = ["banks_5b.json", "banks_5b_names.json", "cik_cache.json", "gsib.json", "crypto_tier1_names.json",
             "crypto_tier2_names.json", "crypto_top.json", "common_english_words.txt"]
PRIVATE_KEYS = ("email", "pdf_dir", "_pdf_dir_note")       # never leave the PC
PC_ONLY = {"mailer.py"}                                    # e-mail delivery: PC only (and switched off)
SKIP_IF_PUBLISHED_WITHIN = 12 * 60                         # the PC published moments ago: don't overwrite it


# ------------------------------------------------------------ cloud side
def run(site_dir: str) -> int:
    from market_pulse import collect, load_cfg
    from . import app_feed, db
    site = Path(site_dir)
    cfg = load_cfg()
    con = db.connect()
    from . import REPORTS
    REPORTS.mkdir(exist_ok=True)
    import os
    force = os.environ.get("MP_FORCE") == "1"      # manual run with "force": fetch everything, publish regardless
    collect(cfg, con, force_all=force, refresh_docs=False)          # news + filings into the cloud archive; no PDFs, no Claude
    prev_path = site / "data" / "feed.json"
    carry = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else {}
    if carry.get("generated"):
        age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(carry["generated"].replace("Z", "+00:00"))).total_seconds()
        if age < SKIP_IF_PUBLISHED_WITHIN and not force:
            log(f"cloud: site feed is {age / 60:.0f} min old (home PC just published); nothing to push")
            return 3
    app_feed.build(cfg, con, carry=carry, invest=False)
    (site / "data").mkdir(parents=True, exist_ok=True)
    try:                                            # Hearings tab: live streams and new hearings, every run, PC on or off
        from . import hearings
        hearings.run()
        shutil.copyfile(ROOT / "app" / "data" / "hearings.json", site / "data" / "hearings.json")
    except Exception as e:  # noqa: BLE001
        log(f"cloud: hearings failed: {e}")
    try:                                            # every stock and coin price, every run, PC on or off
        app_feed.refresh_prices(site / "data" / "prices.json")
    except Exception as e:  # noqa: BLE001
        log(f"cloud: price refresh failed: {e}")
    try:                                            # politician trades: new House/Senate filings every run, PC on or off
        from . import congress
        tf = DATA / "congress" / "trades.json"
        if tf.exists() and len(json.loads(tf.read_text(encoding="utf-8"))) >= 20000:   # only from a full history
            os.environ["MP_SITE_DIR"] = str(site)   # price history + industry codes come from the published copy
            congress.run(max_pages=40)
            shutil.copytree(ROOT / "app" / "data" / "pol", site / "data" / "pol", dirs_exist_ok=True)
        else:
            log("cloud: no politician trade history yet; leaving the published one")
    except Exception as e:  # noqa: BLE001
        log(f"cloud: politician trades failed: {e}")
    shutil.copyfile(ROOT / "app" / "data" / "feed.json", prev_path)
    for f in APP_SHELL:                             # same app code as the engine repo (kept in sync by the PC)
        if (ROOT / "app" / f).exists():
            shutil.copyfile(ROOT / "app" / f, site / f)
    (site / ".nojekyll").write_text("", encoding="utf-8")
    log("cloud: feed ready to publish")
    return 0


# ------------------------------------------------------------ PC side: keep the engine repo's code current
WORKFLOW = """name: Live updates
# Keeps the public Market Pulse app fresh every 15 minutes, day and night, even when the home PC is off.
on:
  schedule:
    - cron: "7,22,37,52 * * * *"
  workflow_dispatch:
    inputs:
      force:
        description: "Fetch every source and publish even if the PC just published"
        type: boolean
        default: false
concurrency:
  group: live
  cancel-in-progress: false
permissions:
  contents: write
  actions: write
jobs:
  live:
    runs-on: ubuntu-latest
    timeout-minutes: 350
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - name: Restore archive
        uses: actions/cache/restore@v4
        with:
          path: |
            data/pulse.db
            data/bankmoney.json
            data/13f
            data/congress
          key: archive-${{ github.run_id }}
          restore-keys: archive-
      - name: Seed archive on first run
        run: |
          mkdir -p data
          [ -f data/pulse.db ] || gunzip -c seed/pulse.db.gz > data/pulse.db
          cp -n seed/data/*.json data/ || true
          mkdir -p data/congress
          [ -f data/congress/trades.json ] || { [ -f seed/congress_trades.json.gz ] && gunzip -c seed/congress_trades.json.gz > data/congress/trades.json; } || true
          [ -f data/congress/_types_v1 ] || [ ! -f seed/congress_types_v1 ] || cp seed/congress_types_v1 data/congress/_types_v1
          if [ ! -f data/congress/_notick_v1 ] && [ -f seed/congress_notick_v1 ] && [ -f seed/congress_trades.json.gz ]; then gunzip -c seed/congress_trades.json.gz > data/congress/trades.json && cp seed/congress_notick_v1 data/congress/_notick_v1; fi
      - name: Check out the site
        env:
          SITE_KEY: ${{ secrets.SITE_DEPLOY_KEY }}
        run: |
          mkdir -p ~/.ssh && printf '%s\\n' "$SITE_KEY" > ~/.ssh/site && chmod 600 ~/.ssh/site
          ssh-keyscan github.com >> ~/.ssh/known_hosts 2>/dev/null
          GIT_SSH_COMMAND="ssh -i ~/.ssh/site" git clone -q --depth 1 git@github.com:SITE_REPO.git site
      - name: Collect, build and publish every 15 minutes (about 5.5 hours per run)
        # GitHub starts scheduled runs only every few hours for this repo (best effort), so one run keeps going and
        # updates on its own 15-minute clock; the next trigger takes over when it ends. Public repo: no minutes cost.
        env:
          MP_FORCE: ${{ github.event.inputs.force == 'true' && '1' || '0' }}
          GIT_SSH_COMMAND: ssh -i ~/.ssh/site
        run: |
          end=$(( $(date +%s) + 330 * 60 )); n=0
          while :; do
            n=$((n + 1))
            # newest code first: the PC may have published a newer app since this run started (never re-publish stale code)
            ( git fetch -q --depth 1 origin main && git reset -q --hard FETCH_HEAD ) || echo "engine refresh failed"
            ( cd site && git fetch -q --depth 1 origin main && git checkout -q -B main FETCH_HEAD && git reset -q --hard FETCH_HEAD ) || echo "site refresh failed"
            set +e; python market_pulse.py cloud site; code=$?; set -e
            if [ "$code" = "0" ]; then
              ( cd site && git checkout -q --orphan "fresh$n" && git add -A &&
                git -c user.name="Market Pulse" -c user.email="actions@users.noreply.github.com" commit -q -m "Market Pulse update $(date -u +'%Y-%m-%d %H:%M') UTC (cloud)" &&
                git push -q -f origin "fresh$n:main" ) || echo "publish failed"
            fi
            export MP_FORCE=0
            now=$(date +%s); [ "$now" -ge "$end" ] && break
            wait=$(( 900 - (now - 420) % 900 )); [ $(( now + wait )) -ge "$end" ] && break
            echo "update $n done (code $code); next in $wait s"; sleep "$wait"
          done
      - name: Save archive
        if: always()
        uses: actions/cache/save@v4
        with:
          path: |
            data/pulse.db
            data/bankmoney.json
            data/13f
            data/congress
          key: archive-${{ github.run_id }}
      - name: Keep the schedule alive
        # GitHub pauses schedules in repos with no commits for 60 days: touch a file once a month
        if: github.event_name == 'schedule'
        run: |
          f=.github/keepalive; m=$(date -u +%Y-%m)
          if [ "$(cat $f 2>/dev/null)" != "$m" ]; then
            echo "$m" > $f && git add $f
            git -c user.name="Market Pulse" -c user.email="actions@users.noreply.github.com" commit -q -m "keepalive $m"
            git push -q || true
          fi
      - name: Start the next run
        # GitHub's schedule can leave hours between runs; each run hands over to the next itself, so the 15-minute
        # updates never stop (the schedule stays as a backup starter). Only one run at a time (concurrency above).
        if: ${{ !cancelled() }}
        env:
          GH_TOKEN: ${{ github.token }}
        run: gh workflow run live.yml --ref "${{ github.ref_name }}" -R "${{ github.repository }}" || echo "could not start the next run"
"""

README = """# Market Pulse engine

The code behind the Market Pulse app (https://{owner}.github.io/{site}/). A GitHub Actions workflow
(`.github/workflows/live.yml`) runs `python market_pulse.py cloud site` every 15 minutes: it collects market,
cybersecurity, quantum, banking and deals news from public sources, rebuilds the app's data file and publishes it to the
site repo, so the app stays live around the clock. AI briefs and the Invest screen are produced on the maintainer's PC
and carried into each update.

Standard library only (Python 3.12). Personal settings (email delivery, local folders) are not included here.
A research tool, not investment advice.
"""


def _git(*args, cwd=ENGINE, timeout=300):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def _export(dest: Path, site_repo: str) -> None:
    owner, site = site_repo.split("/", 1)
    for d in ("pulse", "app", "seed/data", ".github/workflows"):
        (dest / d).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / "market_pulse.py", dest / "market_pulse.py")
    for f in (ROOT / "pulse").glob("*.py"):
        if f.name not in PC_ONLY:
            shutil.copyfile(f, dest / "pulse" / f.name)
    for f in APP_SHELL:
        if (ROOT / "app" / f).exists():
            shutil.copyfile(ROOT / "app" / f, dest / "app" / f)
    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    for k in PRIVATE_KEYS:
        cfg.pop(k, None)
    cfg["app_site"] = {"enabled": False, "repo": site_repo}  # the workflow publishes; never the PC publisher
    (dest / "config.json").write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    for f in SEED_DATA:
        if (DATA / f).exists():
            shutil.copyfile(DATA / f, dest / "seed" / "data" / f)
    (dest / ".github" / "workflows" / "live.yml").write_text(WORKFLOW.replace("SITE_REPO", site_repo), encoding="utf-8")
    (dest / "README.md").write_text(README.format(owner=owner, site=site), encoding="utf-8")
    (dest / ".gitignore").write_text("__pycache__/\ndata/\nlogs/\nreports/\nsite/\napp/data/\n", encoding="utf-8")


def _check_private(dest: Path) -> None:
    """Refuse to push if anything personal slipped into the export."""
    import re
    bad = re.compile(r"[a-z0-9._%+-]+@gmail\.com|C:/Users/|C:\\\\Users\\\\|G:/My Drive|password_file", re.I)
    for f in dest.rglob("*"):
        if f.is_file() and ".git" not in f.parts and f.suffix in (".py", ".json", ".js", ".html", ".md", ".yml"):
            m = bad.search(f.read_text(encoding="utf-8", errors="ignore"))
            if m and f.name != "cloud.py":
                raise RuntimeError(f"personal data in {f.relative_to(dest)}: {m.group(0)}")


def sync_engine(cfg: dict, seed_db: bool = False) -> bool:
    """Push the current code to the engine repo if it changed. Never raises (runs after every publish)."""
    site = cfg.get("app_site") or {}
    repo = site.get("engine_repo")
    if not repo:
        return False
    try:
        url = f"https://github.com/{repo}.git"
        if not (ENGINE / ".git").exists():
            shutil.rmtree(ENGINE, ignore_errors=True)
            subprocess.run(["git", "clone", "-q", url, str(ENGINE)], capture_output=True, text=True, timeout=300, check=True)
            if not _git("branch", "-a").strip():          # brand-new empty repo
                _git("symbolic-ref", "HEAD", "refs/heads/main")
        elif _git("ls-remote", "--heads", "origin").strip():   # nothing to pull while the repo is still empty
            _git("pull", "-q", "--rebase")
        _export(ENGINE, site["repo"])
        if seed_db or not (ENGINE / "seed" / "pulse.db.gz").exists():
            import sqlite3
            tmp = DATA / "seed-tmp.db"
            src = sqlite3.connect(DBDIR / "pulse.db")
            dst = sqlite3.connect(tmp)
            src.backup(dst)
            src.close()
            dst.close()
            with open(tmp, "rb") as fi, gzip.open(ENGINE / "seed" / "pulse.db.gz", "wb", compresslevel=9) as fo:
                shutil.copyfileobj(fi, fo)
            tmp.unlink()
        ct = DATA / "congress" / "trades.json"           # politician trade history, so the cloud can keep it current
        nt_new = (DATA / "congress" / "_notick_v1").exists() and not (ENGINE / "seed" / "congress_notick_v1").exists()   # bonds/funds backfill
        if ct.exists() and (seed_db or nt_new or not (ENGINE / "seed" / "congress_trades.json.gz").exists() or not (ENGINE / "seed" / "congress_types_v1").exists()):
            with open(ct, "rb") as fi, gzip.open(ENGINE / "seed" / "congress_trades.json.gz", "wb", compresslevel=9) as fo:
                shutil.copyfileobj(fi, fo)
            if (DATA / "congress" / "_types_v1").exists():
                (ENGINE / "seed" / "congress_types_v1").write_text("ok", encoding="utf-8")
            if (DATA / "congress" / "_notick_v1").exists():
                (ENGINE / "seed" / "congress_notick_v1").write_text("ok", encoding="utf-8")
        _check_private(ENGINE)
        _git("add", "-A")
        if not _git("status", "--porcelain").strip():
            return False
        owner = repo.split("/")[0]
        _git("-c", f"user.name={owner}", "-c", f"user.email={owner}@users.noreply.github.com",
             "commit", "-q", "-m", f"Sync code {dt.datetime.now():%Y-%m-%d %H:%M}")
        _git("push", "-q", "-u", "origin", "HEAD")
        log(f"cloud: engine code synced to {repo}")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"cloud: engine sync failed: {e}")
        return False


def code_hash() -> str:
    h = hashlib.sha1()
    for f in sorted([ROOT / "market_pulse.py", ROOT / "config.json", *(ROOT / "pulse").glob("*.py"),
                     *[ROOT / "app" / x for x in APP_SHELL]]):
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()
