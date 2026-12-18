"""Wickline soundtrack: keeps the game's music in step with the user's Google Drive folder "Wickline soundtrack".

Source: the folder shared from the Quant official account into Trade for Knowledge's My Drive (Google Drive for
desktop mounts shortcut targets under G:\\.shortcut-targets-by-id\\<id>\\Wickline soundtrack). Drop a beat or song in
it and the next Market Pulse run picks it up.

Every run (cheap when nothing changed: one folder listing):
  - new or changed audio files (wav, mp3, m4a, aac, flac, ogg, aif) are converted with ffmpeg to AAC 96 kbps .m4a with
    loudness levelled to -16 LUFS (so every track plays at the same volume) and "faststart" (starts playing at once);
  - exact duplicates (e.g. "2001.wav" and "2001 (1).wav") are kept once (content hash);
  - files removed from the folder are removed from the game;
  - a leading tempo in the name ("170 don 5", 60-220) becomes the track's BPM, used to match fast beats to fast modes;
    a small leading number ("2 world on pause") is an album track number and is dropped from the title;
  - music.json (the track list) and the tracks go to the music site (git repo data/wickline-music -> GitHub Pages),
    pushed as normal commits so only new tracks upload. The game streams from there.
ffmpeg: the copy bundled with D:\\Tools\\media-venv (imageio-ffmpeg) unless config "ffmpeg" says otherwise.
CLI: python market_pulse.py music [N]   - convert up to N new tracks now (default 400) and publish."""
import datetime as dt
import glob
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import DATA, ROOT
from .util import log

SITE = DATA / "wickline-music"
STATE = DATA / "wickline-music-state.json"
AUDIO = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".aif", ".aiff", ".wma", ".opus"}
FF_DEFAULT = r"D:\Tools\media-venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v9.0.2.exe"


def source_dir(cfg: dict) -> Path | None:
    # Google Drive for desktop can be slow to show the shared folder (it streams on demand): try a few times, and say
    # so in the log instead of skipping silently
    p = (cfg or {}).get("wickline_music_src")
    for _ in range(4):
        if p and Path(p).is_dir():
            return Path(p)
        for root in ("G:\\.shortcut-targets-by-id\\*\\*", "G:\\My Drive\\*"):
            for d in glob.glob(root):
                if re.fullmatch(r"wickline\s*soundtrack", os.path.basename(d).strip(), re.I) and os.path.isdir(d):
                    return Path(d)
        time.sleep(5)
    log("music: the Drive folder 'Wickline soundtrack' isn't reachable (is Google Drive running?); new songs wait for the next run")
    return None


def ffmpeg(cfg: dict) -> str | None:
    for p in ((cfg or {}).get("ffmpeg"), FF_DEFAULT, "ffmpeg"):
        if p and (Path(p).exists() or p == "ffmpeg"):
            return p
    return None


def parse_name(stem: str) -> tuple[str, int | None]:
    """'170 don 8( for youtube freestyle video) ' -> ('don 8', 170); '2 world on pause (1)' -> ('world on pause', None)."""
    t = re.sub(r"\s*\((\d+)\)\s*$", "", stem.strip())               # Drive's duplicate marker "(1)"
    t = re.sub(r"\s*\([^)]*\)\s*", " ", t)                           # notes in brackets
    bpm = None
    m = re.search(r"\b(?:bpm\s*(\d{2,3})|(\d{2,3})\s*bpm)\b", t, re.I)       # "Bpm 128 welcome..." / "...128bpm"
    if m and 60 <= int(m.group(1) or m.group(2)) <= 220:
        bpm = int(m.group(1) or m.group(2))
        t = (t[:m.start()] + " " + t[m.end():]).strip()
    m = re.match(r"^(\d{1,3})\s+(.+)$", t.strip()) if bpm is None else None
    if m:
        n = int(m.group(1))
        if 60 <= n <= 220:
            bpm, t = n, m.group(2)
        elif n < 60:
            t = m.group(2)                                            # album track number
    t = re.sub(r"\s+", " ", t).strip(" -_.")
    return (t or stem.strip()), bpm


def _hash(p: Path) -> str:
    h = hashlib.sha1()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _slug(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:40] or "track"


def _duration(ff: str, f: Path) -> float | None:
    r = subprocess.run([ff, "-hide_banner", "-i", str(f)], capture_output=True, text=True, timeout=60)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    return round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 1) if m else None


def _git(*a, check=True):
    return subprocess.run(["git", "-C", str(SITE), *a], capture_output=True, text=True, timeout=1800, check=check)


def sync(cfg: dict, max_new: int = 25, budget_s: int = 420, push: bool = True) -> int:
    """Bring the music site in line with the Drive folder. Returns the number of tracks changed."""
    src = source_dir(cfg)
    if not src:
        return 0
    ff = ffmpeg(cfg)
    if not ff:
        log("music: no ffmpeg; skipping")
        return 0
    lock = DATA / "wickline-music.lock"
    try:                                                # one sync at a time (a long backfill and the 15-minute run)
        if time.time() - lock.stat().st_mtime < 900:
            log("music: another sync is running; skipping")
            return 0
    except OSError:
        pass
    lock.write_text(str(os.getpid()), encoding="utf-8")
    try:
        return _sync(cfg, src, ff, max_new, budget_s, push)
    finally:
        lock.unlink(missing_ok=True)


def _sync(cfg, src, ff, max_new, budget_s, push) -> int:
    try:
        st = json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {"files": {}, "tracks": {}}
    files, tracks = st["files"], st["tracks"]          # files: name -> {sig, hash};  tracks: hash -> {id, t, bpm, d, f, kind, src}
    (SITE / "tracks").mkdir(parents=True, exist_ok=True)
    listing = {}
    for e in os.scandir(src):
        if e.is_file() and Path(e.name).suffix.lower() in AUDIO:
            s = e.stat()
            listing[e.name] = f"{s.st_size}-{int(s.st_mtime)}"
    # config "music_exclude": song titles kept out of the game even though the file stays in the Drive folder
    # (matched on the file name without its extension, ignoring case); treated exactly like a file removed from the folder
    # read fresh from config.json: a long run loads its config when it starts, and an edit made since then (songs taken
    # out or brought back) would otherwise be undone by that run
    try:
        excl = json.loads((ROOT / "config.json").read_text(encoding="utf-8")).get("music_exclude")
    except (OSError, ValueError):
        excl = None
    skip = {x.strip().lower() for x in ((excl if excl is not None else cfg.get("music_exclude")) or [])}
    for n in [n for n in listing if Path(n).stem.strip().lower() in skip]:
        listing.pop(n)
    changed, t_end, done = 0, time.time() + budget_s, 0
    for name in [n for n in files if n not in listing]:                       # removed from the folder
        files.pop(name)
    for name in sorted(listing):
        if files.get(name, {}).get("sig") == listing[name]:
            continue
        if done >= max_new or time.time() > t_end:
            break
        p = src / name
        try:
            h = _hash(p)
        except OSError as e:
            log(f"music: can't read {name}: {e}")
            continue
        files[name] = {"sig": listing[name], "hash": h}
        if h in tracks and (SITE / "tracks" / tracks[h]["f"]).exists():
            continue                                                            # a duplicate of a track we have
        title, bpm = parse_name(Path(name).stem)
        out = f"{_slug(title)}-{h[:6]}.m4a"
        r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(p), "-vn", "-map_metadata", "-1",
                            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-ar", "44100", "-ac", "2", "-c:a", "aac", "-b:a", "96k",
                            "-movflags", "+faststart", str(SITE / "tracks" / out)], capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            log(f"music: convert failed for {name}: {r.stderr[-200:]}")
            files.pop(name, None)
            continue
        tracks[h] = {"id": h[:10], "t": title, "bpm": bpm, "d": _duration(ff, SITE / "tracks" / out), "f": out,
                     "kind": "beat" if bpm else "song", "src": name, "added": dt.date.today().isoformat()}
        done += 1
        changed += 1
        (DATA / "wickline-music.lock").touch()          # still working: keeps the other run away
    live = {v["hash"] for v in files.values()}
    for h in [h for h in tracks if h not in live]:
        try:
            (SITE / "tracks" / tracks[h]["f"]).unlink(missing_ok=True)
        except OSError:
            pass
        tracks.pop(h)
        changed += 1
    for v in tracks.values():                                                   # naming rules apply to existing tracks too
        if v.get("src"):
            v["t"], v["bpm"] = parse_name(Path(v["src"]).stem)
            v["kind"] = "beat" if v["bpm"] else "song"
    keep = {v["f"] for v in tracks.values()}
    for f in (SITE / "tracks").glob("*.m4a"):                                   # leftovers from failed runs
        if f.name not in keep:
            f.unlink(missing_ok=True)
    order = sorted(tracks.values(), key=lambda x: (x["kind"] != "song", x.get("bpm") or 0, x["t"].lower()))
    manifest = {"updated": dt.datetime.now().isoformat(timespec="minutes"), "n": len(order),
                "tracks": [{k: x[k] for k in ("id", "t", "bpm", "d", "f", "kind")} for x in order]}
    old = None
    try:
        old = json.loads((SITE / "music.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if not old or old.get("tracks") != manifest["tracks"]:
        (SITE / "music.json").write_text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        changed = changed or 1
    STATE.write_text(json.dumps(st), encoding="utf-8")
    pending = sum(1 for n in listing if files.get(n, {}).get("sig") != listing[n])
    log(f"music: {done} new tracks converted, {len(tracks)} in the game" + (f", {pending} more next run" if pending else ""))
    if changed and push:
        publish(cfg)
    return changed


def publish(cfg: dict) -> bool:
    """Commit and push the music site (normal commits: only new tracks upload)."""
    repo = (cfg or {}).get("wickline_music_repo", "teapoop0001/wickline-music")
    try:
        if not (SITE / ".git").exists():
            _git("init", "-q", "-b", "main")
            (SITE / ".nojekyll").write_text("", encoding="utf-8")
        if not (SITE / "index.html").exists():
            (SITE / "index.html").write_text('<!doctype html><meta charset="utf-8"><title>Wickline soundtrack</title>'
                                             '<p>Music for the Wickline game in <a href="https://teapoop0001.github.io/market-pulse/">Market Pulse</a>. '
                                             'Track list: <a href="music.json">music.json</a></p>\n', encoding="utf-8")
        _git("add", "-A")
        owner = repo.split("/")[0]
        if _git("status", "--porcelain").stdout.strip():
            _git("-c", f"user.name={owner}", "-c", f"user.email={owner}@users.noreply.github.com", "commit", "-q", "-m",
                 f"Wickline soundtrack {dt.datetime.now():%Y-%m-%d %H:%M}")
        r = _git("push", "-q", f"https://github.com/{repo}.git", "main", check=False)     # also sends anything an earlier push missed
        if r.returncode != 0:
            log(f"music: push to {repo} failed: {r.stderr.strip()[-200:]}")
            return False
        log(f"music: published to https://{owner}.github.io/{repo.split('/')[1]}/")
        return True
    except Exception as e:  # noqa: BLE001
        log(f"music: publish failed: {e}")
        return False
