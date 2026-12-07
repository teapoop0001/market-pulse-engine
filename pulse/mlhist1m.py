"""Half a year of real 1-minute candles for the Moneyline chart archive (pulse/mlcharts.py keeps them from then on).

Yahoo only serves the last 30 days of 1-minute candles, so the older months come from free public sources:
  - crypto: Binance's public data dumps (data.binance.vision), the real exchange candles;
  - index futures, metals, oil and US stocks: Dukascopy's public 1-minute candles (CFD prices that track the futures /
    shares closely).
Each older stretch is scaled to meet the Yahoo candles exactly where they join (same idea as the game's gap closing),
and only fills time BEFORE the Yahoo 1-minute data - wherever Yahoo has candles, Yahoo's stay.

Run: python -m pulse.mlhist1m [days]   (default 183). Safe to re-run: it only adds missing minutes."""
import csv
import datetime as dt
import io
import json
import lzma
import struct
import sys
import time
import urllib.error
import urllib.request
import zipfile

from . import mlcharts
from .util import log

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
BINANCE = {"BTC-USD": "BTCUSDT", "ETH-USD": "ETHUSDT", "SOL-USD": "SOLUSDT", "XRP-USD": "XRPUSDT", "DOGE-USD": "DOGEUSDT",
           "ADA-USD": "ADAUSDT", "AVAX-USD": "AVAXUSDT", "LINK-USD": "LINKUSDT", "BNB-USD": "BNBUSDT", "LTC-USD": "LTCUSDT"}
DUKAS = {"YM=F": "USA30IDXUSD", "CL=F": "LIGHTCMDUSD", "AAPL": "AAPLUSUSD", "TSLA": "TSLAUSUSD", "NVDA": "NVDAUSUSD", "SPY": "SPYUSUSD", "QQQ": "QQQUSUSD"}
# HistData.com free M1 files (yearly zips for past years, monthly for the current one): index CFDs, gold, silver, WTI
HISTDATA = {"NQ=F": "NSXUSD", "ES=F": "SPXUSD", "GC=F": "XAUUSD", "SI=F": "XAGUSD", "CL=F": "WTIUSD"}


def _histdata(pair: str, start: dt.date, end: dt.date) -> dict:
    """{ts: [o,h,l,c,v]} from HistData's free download form (the same POST its download button makes). Its times are
    a fixed Eastern offset; the offset is checked against Yahoo in _splice (see _best_shift), so they're stored as
    'EST' here (UTC-5) and shifted there if the data says otherwise."""
    import http.cookiejar
    cj = http.cookiejar.CookieJar(); op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    periods = [(y, None) for y in range(start.year, end.year)] + [(end.year, m) for m in range(1, end.month + 1)]
    out = {}
    for y, m in periods:
        page = f"https://www.histdata.com/download-free-forex-historical-data/?/ascii/1-minute-bar-quotes/{pair.lower()}/{y}" + (f"/{m}" if m else "")
        try:
            html = op.open(urllib.request.Request(page, headers={"User-Agent": UA}), timeout=60).read().decode("utf-8", "replace")
            tk = html.split('name="tk" id="tk" value="', 1)[1].split('"', 1)[0]
            form = f"tk={tk}&date={y}&datemonth={y}{m:02d}" if m else f"tk={tk}&date={y}&datemonth={y}"
            form += f"&platform=ASCII&timeframe=M1&fxpair={pair}"
            raw = op.open(urllib.request.Request("https://www.histdata.com/get.php", data=form.encode(), method="POST",
                          headers={"User-Agent": UA, "Referer": page, "Content-Type": "application/x-www-form-urlencoded"}), timeout=120).read()
            z = zipfile.ZipFile(io.BytesIO(raw))
            for line in io.TextIOWrapper(z.open([n for n in z.namelist() if n.endswith(".csv")][0]), encoding="utf-8"):
                p = line.strip().split(";")
                if len(p) < 6: continue
                t = int(dt.datetime.strptime(p[0], "%Y%m%d %H%M%S").replace(tzinfo=dt.timezone.utc).timestamp()) + 5 * 3600
                out[str(t)] = [float(p[1]), float(p[2]), float(p[3]), float(p[4]), 0]
            print(f"  {pair} {y}{'-%02d' % m if m else ''}: {len(out)} minutes so far", flush=True)
        except Exception as e:  # noqa: BLE001
            log(f"mlhist1m: HistData {pair} {y}/{m} failed ({str(e)[:60]})")
        time.sleep(3)                                                                   # polite
    return out


def _best_shift(have: dict, old: dict) -> int:
    """Seconds to add to the older source's times so its minutes line up with Yahoo's (checks -1h..+1h around it)."""
    yts = sorted(map(int, have))[:4000]
    best, score = 0, None
    for sh in (-3600, 0, 3600):
        rs = [have[str(t)][3] / old[str(t - sh)][3] for t in yts if str(t - sh) in old and old[str(t - sh)][3]]
        if len(rs) < 200: continue
        m = sorted(rs)[len(rs) // 2]; dev = sorted(abs(r / m - 1) for r in rs)[len(rs) // 2]
        if score is None or dev < score: best, score = sh, dev
    return best


def _get(url: str, timeout: int = 60) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout) as r:
        return r.read()


def _binance(sym: str, start: dt.date, end: dt.date) -> dict:
    """{ts: [o,h,l,c,v]} from Binance monthly dumps (whole months) and daily dumps (the rest)."""
    out, d = {}, start
    def eat(raw: bytes):
        z = zipfile.ZipFile(io.BytesIO(raw))
        for row in csv.reader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8")):
            if not row or not row[0].isdigit(): continue
            t = int(row[0]); t = t // 1_000_000 if t > 10**14 else t // 1000          # microseconds since 2025, ms before
            o, h, l, c, v = (float(x) for x in row[1:6])
            out[str(t)] = [o, h, l, c, v]
    base = "https://data.binance.vision/data/spot"
    while d <= end:
        first, nxt = d.replace(day=1), (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        if d == first and nxt - dt.timedelta(days=1) <= end:
            try:
                eat(_get(f"{base}/monthly/klines/{sym}/1m/{sym}-1m-{d:%Y-%m}.zip")); d = nxt; continue
            except Exception:  # noqa: BLE001  (month not published yet: fall back to days)
                pass
        try:
            eat(_get(f"{base}/daily/klines/{sym}/1m/{sym}-1m-{d:%Y-%m-%d}.zip"))
        except Exception:  # noqa: BLE001
            pass
        d += dt.timedelta(days=1)
    return out


def _dukas(sym: str, start: dt.date, end: dt.date) -> dict:
    """{ts: [o,h,l,c,v]} from Dukascopy's daily 1-minute bid candle files (raw integer prices; scaled later)."""
    out, d, misses = {}, start, 0
    probe = end - dt.timedelta(days=(end.weekday() - 2) % 7 + 7)                     # a recent Wednesday: does the symbol exist?
    if _dukas_get(sym, probe) is None: log(f"mlhist1m: {sym} not on Dukascopy"); return {}
    while d <= end:
        if d.weekday() == 5: d += dt.timedelta(days=1); continue                       # Saturday: everything here is closed
        try:
            raw = _dukas_get(sym, d)
            if raw:
                b = lzma.decompress(raw); day0 = int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())
                for i in range(0, len(b) - 23, 24):
                    s, o, c, lo, hi, v = struct.unpack(">5if", b[i:i + 24])
                    if v <= 0: continue                                                # flat filler minutes (market closed)
                    out[str(day0 + s)] = [o, hi, lo, c, v]
            misses = 0
        except Exception:  # noqa: BLE001
            misses += 1
            if misses > 12 and not out: return {}                                      # this instrument doesn't exist there
        time.sleep(6)                                                                   # polite: Dukascopy blocks faster clients (429 / 503)
        d += dt.timedelta(days=1)
    return out


def _dukas_get(sym: str, d: dt.date):
    """One day's file. Waits and retries when told to slow down (429). None = no such file / symbol."""
    url = f"https://datafeed.dukascopy.com/datafeed/{sym}/{d.year}/{d.month - 1:02d}/{d.day:02d}/BID_candles_min_1.bi5"
    for wait in (30, 120, 300, 600, 900):
        try:
            return _get(url, 30)
        except urllib.error.HTTPError as e:
            if e.code == 404: return None
            if e.code not in (429, 503): raise                                         # 503 = a temporary block after too many requests
            log(f"mlhist1m: Dukascopy says slow down; waiting {wait}s"); time.sleep(wait)
        except (TimeoutError, OSError):
            time.sleep(wait / 4)
    raise RuntimeError("Dukascopy kept refusing")


def _splice(have: dict, old: dict) -> int:
    """Scale the older source to meet the Yahoo candles and add only the minutes before them. Returns minutes added."""
    if not old: return 0
    yts = sorted(map(int, have)); ots = sorted(map(int, old))
    if yts:
        j = yts[0]; common = [t for t in yts[:3000] if str(t) in old][:200]
        if common:                                                                     # median close ratio over the overlap
            rs = sorted(have[str(t)][3] / old[str(t)][3] for t in common if old[str(t)][3]); f = rs[len(rs) // 2]
        else:
            prev = [t for t in ots if t < j]
            if not prev: return 0
            f = have[str(j)][0] / old[str(prev[-1])][3]
    else:
        j, f = 10**12, 1.0
    n = 0
    for t in ots:
        if t >= j or str(t) in have: continue
        o, h, l, c, v = old[str(t)]
        have[str(t)] = [mlcharts._sig(o * f), mlcharts._sig(max(o, h, c) * f), mlcharts._sig(min(o, l, c) * f), mlcharts._sig(c * f), int(float(f"{(v or 0):.3g}"))]
        n += 1
    return n


def run(days: int = 183) -> None:
    mlcharts.STORE.mkdir(parents=True, exist_ok=True)
    end = dt.date.today() - dt.timedelta(days=1); start = end - dt.timedelta(days=days)
    only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None                  # optional: python -m pulse.mlhist1m 730 NQ=F,ES=F
    for sym, _ in mlcharts._assets():
        if only and sym not in only: continue
        if sym in HISTDATA and not (sym in DUKAS and only):                            # oil: HistData only from mid-2026, the rest from Dukascopy
            f = mlcharts.STORE / f"{sym.replace('=', '_')}_1m.json"
            have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
            first = min(map(int, have)) if have else None
            stop = dt.datetime.fromtimestamp(first, dt.timezone.utc).date() if first else end
            if stop <= start: log(f"mlhist1m: {sym} already covered"); continue
            old = _histdata(HISTDATA[sym], start, stop)
            sh = _best_shift(have, old)
            if sh: old = {str(int(t) + sh): v for t, v in old.items()}
            n = _splice(have, old)
            f.write_text(json.dumps(have, separators=(",", ":")), encoding="utf-8")
            log(f"mlhist1m: {sym} +{n} minutes from HistData (time shift {sh // 3600:+d}h, {len(have)} total)")
            print(f"{sym:9} +{n:>7} minutes (HistData, shift {sh // 3600:+d}h)  total {len(have):>7}", flush=True)
            continue
        if sym in DUKAS:                               # Dukascopy: 30 days at a time, newest first, saved after each block
            f = mlcharts.STORE / f"{sym.replace('=', '_')}_1m.json"
            have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
            first = min(map(int, have)) if have else None
            stop = dt.datetime.fromtimestamp(first, dt.timezone.utc).date() if first else end
            added = 0
            while stop > start:
                b0 = max(start, stop - dt.timedelta(days=30))
                try:
                    old = _dukas(DUKAS[sym], b0, stop)
                except Exception as e:  # noqa: BLE001
                    global INCOMPLETE
                    INCOMPLETE = True
                    log(f"mlhist1m: {sym} stopped at {stop} ({str(e)[:60]})"); break
                if not old: break
                n = _splice(have, old); added += n
                f.write_text(json.dumps(have, separators=(",", ":")), encoding="utf-8")
                print(f"{sym:9} {b0} -> {stop}: +{n} minutes", flush=True)
                stop = b0
            log(f"mlhist1m: {sym} +{added} minutes ({len(have)} total)")
            continue
        f = mlcharts.STORE / f"{sym.replace('=', '_')}_1m.json"
        have = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        first = min(map(int, have)) if have else None
        stop = dt.datetime.fromtimestamp(first, dt.timezone.utc).date() if first else end
        if stop <= start: log(f"mlhist1m: {sym} already covered"); continue
        t0 = time.time()
        try:
            old = _binance(BINANCE[sym], start, stop) if sym in BINANCE else _dukas(DUKAS[sym], start, stop) if sym in DUKAS else {}
        except Exception as e:  # noqa: BLE001
            log(f"mlhist1m: {sym} failed ({str(e)[:60]})"); continue
        n = _splice(have, old)
        f.write_text(json.dumps(have, separators=(",", ":")), encoding="utf-8")
        log(f"mlhist1m: {sym} +{n} minutes ({len(have)} total, {time.time() - t0:.0f}s)")
        print(f"{sym:9} +{n:>7} minutes  total {len(have):>7}", flush=True)


INCOMPLETE = False                                     # a market stopped early (Dukascopy kept refusing): exit code 1, so the startup job tries again

if __name__ == "__main__":
    run(int(sys.argv[1]) if len(sys.argv) > 1 else 183)
    sys.exit(1 if INCOMPLETE else 0)
