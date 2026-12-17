"""Moneyline chart archive: real candles for the game that only ever grow, so the dealer never runs out of fresh charts.

The game ships with a snapshot (Practice Game/market-data.json: 2,400 five-minute and 2,000 hourly candles per market).
Here every market's 5-minute (Yahoo keeps 60 days) and 1-hour (2 years) candles are merged into an archive on the PC
once a week - new candles added, old ones never dropped - and published in pieces that don't change once complete:
5-minute candles by month, hourly candles by half-year. Also "5mx": 5-minute candles by month added up from the
1-minute archive (back to 2024; compact form with "s": 300), so 5-minute rounds and their 1h / 4h / daily views reach far
beyond Yahoo's 60 days. They go to the game's asset site (the same repo as the
soundtrack, pulse/music.py: normal commits, so only new pieces upload). The game loads a few random pieces in the
background and merges them into its chart pool; together with its "charts you've played" memory, rounds don't repeat.
Output: <music site>/charts/index.json + charts/<SYM>/<tf>/<piece>.json ({"t0", "dt", "c"} like market-data.json)."""
import datetime as dt
import json
import time
import urllib.request
from pathlib import Path

from . import DATA, ROOT
from .util import log

STORE = DATA / "moneyline-charts"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"   # Yahoo's chart API needs a browser-style client (same as fetch_data.py)
FRAMES = [("1m", "30d"), ("5m", "60d"), ("1h", "730d")]         # Yahoo keeps 30 days of 1-minute candles (fetched in 7-day chunks): the weekly run never misses a week


def _assets() -> list[tuple[str, str]]:
    """The game's markets, read from its own data snapshot."""
    md = ROOT.parent / "Practice Game" / "market-data.json"
    try:
        return [(m["sym"], m["name"]) for m in json.loads(md.read_text(encoding="utf-8"))]
    except Exception:  # noqa: BLE001
        return []


def _sig(v: float) -> float:
    return float(f"{v:.5g}")


def _fetch(sym: str, interval: str, rng: str) -> dict:
    if interval == "1m":                                   # Yahoo keeps 30 days of 1-minute candles, served 7 days per request
        out, now = {}, int(time.time())
        for k in range(5):
            p2 = now - k * 7 * 86400; p1 = max(now - 29 * 86400, p2 - 7 * 86400)
            if p1 >= p2: break
            try:
                out.update(_fetch_url(sym, f"period1={p1}&period2={p2}&interval=1m"))
            except Exception as e:  # noqa: BLE001
                log(f"mlcharts: {sym} 1m chunk {k} failed ({str(e)[:50]})")
            time.sleep(0.6)
        return out
    return _fetch_url(sym, f"range={rng}&interval={interval}")


def _fetch_url(sym: str, q: str) -> dict:
    u = f"https://query2.finance.yahoo.com/v8/finance/chart/{sym.replace('=', '%3D')}?{q}"
    j = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=60).read())
    r = j["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    out = {}
    for t, o, h, l, c, v in zip(r["timestamp"], q["open"], q["high"], q["low"], q["close"], q.get("volume") or [0] * len(r["timestamp"])):
        if None in (o, h, l, c) or min(o, h, l, c) <= 0:
            continue
        h, l = max(h, o, c), min(l, o, c)
        out[str(t)] = [_sig(o), _sig(h), _sig(l), _sig(c), int(float(f"{(v or 0):.3g}"))]
    return out


def _piece(ts: int, tf: str) -> str:
    d = dt.datetime.fromtimestamp(ts, dt.timezone.utc)
    if tf == "1m":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    return f"{d:%Y-%m}" if tf == "5m" else f"{d.year}H{1 if d.month <= 6 else 2}"


def update(min_age_days: float = 5) -> int:
    """Merge the latest candles into the archive (about weekly). Returns candles added."""
    STORE.mkdir(parents=True, exist_ok=True)
    stamp = STORE / "_updated"
    if stamp.exists() and time.time() - stamp.stat().st_mtime < min_age_days * 86400:
        return 0
    added = 0
    for sym, _ in _assets():
        for tf, rng in FRAMES:
            f = STORE / f"{sym.replace('=', '_')}_{tf}.json"
            have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
            try:
                new = _fetch(sym, tf, rng)
            except Exception as e:  # noqa: BLE001
                log(f"mlcharts: {sym} {tf} failed ({str(e)[:60]})"); time.sleep(2); continue
            n0 = len(have); have.update(new); added += len(have) - n0
            f.write_text(json.dumps(have, separators=(",", ":")), encoding="utf-8")
            time.sleep(0.7)
    stamp.write_text(dt.datetime.now().isoformat(), encoding="utf-8")
    log(f"mlcharts: +{added} candles in the Moneyline chart archive")
    return added


def _five(have1: dict) -> dict:
    """5-minute candles added up from the 1-minute archive (it reaches back to 2024; Yahoo only keeps 60 days of 5-minute)."""
    out: dict = {}
    for t in sorted(have1, key=int):
        k = have1[t]; b = str(int(t) // 300 * 300)
        x = out.get(b)
        if x is None:
            out[b] = [k[0], k[1], k[2], k[3], k[4] if len(k) > 4 else 0]
        else:
            x[1] = max(x[1], k[1]); x[2] = min(x[2], k[2]); x[3] = k[3]; x[4] += k[4] if len(k) > 4 else 0
    for x in out.values():
        x[4] = int(float(f"{x[4]:.3g}"))
    return out


def _compact(ts: list, have: dict, step: int = 60) -> dict:
    """1-minute pieces in a small form (two years of them would be ~600 MB as plain candles):
    u = the price step (6 significant digits of the first price), p0 = the first open in steps,
    k = per candle [open - previous close, high - open, low - open, close - open, volume (2 significant digits)] in steps,
    g = [[index, seconds]] wherever the gap to the candle before isn't 60 s. The game rebuilds the plain candles."""
    import math
    p = have[str(ts[0])][0]
    u = 10 ** (math.floor(math.log10(abs(p) or 1)) - 5)                               # 6 significant digits (NQ: 0.1, finer than its 0.25 tick)
    q = lambda v: int(round(v / u))
    k, g, prev = [], [], None
    for i, t in enumerate(ts):
        o, h, l, c = (q(x) for x in have[str(t)][:4]); v = have[str(t)][4] if len(have[str(t)]) > 4 else 0
        k += [o - (prev if prev is not None else o), h - o, l - o, c - o, int(float(f"{(v or 0):.2g}"))]
        if i and t - ts[i - 1] != step: g.append([i, t - ts[i - 1]])
        if prev is None: p0 = o
        prev = c
    rec = {"t0": ts[0], "u": u, "p0": p0, "g": g, "k": k}
    if step != 60:
        rec["s"] = step                                    # the game's unpack uses it as the normal gap
    return rec


def write_site(site: Path) -> int:
    """Write the pieces into the game's asset site; unchanged pieces are left alone (no new commit for them)."""
    out = site / "charts"
    index, n = {}, 0
    jobs = [(f, f.stem.rsplit("_", 1)[1]) for f in sorted(STORE.glob("*_*.json"))]
    jobs += [(f, "5mx") for f in sorted(STORE.glob("*_1m.json"))]      # "5mx": two years of 5-minute candles from the 1-minute archive
    for f, tf in jobs:
        sym_s = f.stem.rsplit("_", 1)[0]
        sym = sym_s.replace("_", "=") if sym_s.endswith("_F") else sym_s
        have = json.loads(f.read_text(encoding="utf-8"))
        if tf == "5mx":
            have = _five(have)
        pieces: dict = {}
        for t in sorted(have, key=int):
            pieces.setdefault(_piece(int(t), "5m" if tf == "5mx" else tf), []).append(int(t))
        for name, ts in pieces.items():
            if len(ts) < 150:                              # too short to deal a round from
                continue
            rec = _compact(ts, have) if tf == "1m" else _compact(ts, have, 300) if tf == "5mx" else {"t0": ts[0], "dt": [ts[i] - ts[i - 1] for i in range(1, len(ts))], "c": [have[str(t)] for t in ts]}
            p = out / sym.replace("=", "_") / tf / f"{name}.json"
            body = json.dumps(rec, separators=(",", ":"))
            if not p.exists() or p.read_text(encoding="utf-8") != body:
                p.parent.mkdir(parents=True, exist_ok=True); p.write_text(body, encoding="utf-8"); n += 1
            index.setdefault(sym, {}).setdefault(tf, []).append([name, len(ts)])
    (out / "index.json").write_text(json.dumps({"updated": dt.date.today().isoformat(), "markets": index}, separators=(",", ":")), encoding="utf-8")
    return n


def run(cfg: dict | None = None) -> None:
    try:
        if not update():
            return
        from . import music
        n = write_site(music.SITE)
        log(f"mlcharts: {n} chart pieces written")
        music.publish(cfg or {})
    except Exception as e:  # noqa: BLE001
        log(f"mlcharts: failed: {e}")


if __name__ == "__main__":
    update(0)
    from . import music
    print(write_site(music.SITE))
