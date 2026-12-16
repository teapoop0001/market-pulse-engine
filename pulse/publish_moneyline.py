"""Publishes Moneyline as its own app: https://teapoop0001.github.io/moneyline/  (repo teapoop0001/moneyline).

Practice Game/build.py builds the game three ways from the same sources: the artifact copy, the copy inside Bag Benders
HQ (app/wickline/) and the standalone app (Practice Game/standalone/). This pushes the standalone folder whenever its
files change, so every Moneyline update made for HQ reaches the separate app too. Called after each HQ publish
(publish_app.publish); on the cloud runner the Practice Game folder does not exist and this does nothing.

Run by hand:  python -m pulse.publish_moneyline        (add --force to push even when nothing changed)
"""
import datetime as dt
import hashlib
import shutil
import subprocess
import sys

from . import DATA, ROOT
from .util import log

REPO = "teapoop0001/moneyline"
SRC = ROOT.parent / "Practice Game" / "standalone"
SITE = DATA / "moneyline-site"
STAMP = DATA / "moneyline-published.txt"           # hash of the last pushed files


def _git(*args):
    r = subprocess.run(["git", *args], cwd=SITE, capture_output=True, text=True, timeout=300)
    if r.returncode:
        raise RuntimeError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def _hash() -> str:
    h = hashlib.sha256()
    for p in sorted(SRC.iterdir()):
        if p.is_file():
            h.update(p.name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def publish(force: bool = False) -> bool:
    if not (SRC / "index.html").exists():
        return False
    try:
        digest = _hash()
        if not force and STAMP.exists() and STAMP.read_text(encoding="utf-8").strip() == digest:
            return False
        if SITE.exists():
            shutil.rmtree(SITE, ignore_errors=True)
        SITE.mkdir(parents=True, exist_ok=True)
        for p in SRC.iterdir():
            if p.is_file():
                shutil.copyfile(p, SITE / p.name)
        owner = REPO.split("/")[0]
        _git("init", "-q", "-b", "main")
        _git("add", "-A")
        _git("-c", f"user.name={owner}", "-c", f"user.email={owner}@users.noreply.github.com",
             "commit", "-q", "-m", f"Moneyline update {dt.datetime.now():%Y-%m-%d %H:%M}")
        _git("push", "-q", "-f", f"https://github.com/{REPO}.git", "main")   # one fresh commit each time (5 MB page)
        STAMP.write_text(digest, encoding="utf-8")
        log(f"moneyline: published to https://{owner}.github.io/{REPO.split('/')[1]}/")
        return True
    except Exception as e:  # noqa: BLE001  (must never break a collect run)
        log(f"moneyline: publish failed: {e}")
        return False


if __name__ == "__main__":
    print("published" if publish(force="--force" in sys.argv) else "nothing new (or failed: see log)")
