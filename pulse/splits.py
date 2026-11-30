"""Stock split history for every stock and ETF on the Invest search, plus splits that are announced but not done yet.

Sources (tested 2026-11-30; public, no login):
  - Yahoo chart split events (query1.finance.yahoo.com/v8/finance/chart/<T>?range=max&interval=3mo&events=split): every
    split since the stock first traded, with its date and ratio (numerator = new shares, denominator = old shares, so
    4:1 is a forward split and 1:8 a reverse split). Also the first trading date. Splits are rare, so each ticker is
    re-checked every 60 days; a few hundred per run until every ticker has been done once.
  - Nasdaq splits calendar (api.nasdaq.com/api/calendar/splits, via curl: Nasdaq refuses Python's TLS): upcoming and
    just-done splits with their effective dates. Cached 6 hours. A ticker on it is re-checked right after its date so
    the history shows the new split within a day.
Output: attached to each stock's search card (data/s shards) by app_feed.write_search as r["spl"].
CLI: python market_pulse.py splits [N]  - check the N stalest tickers now (default 600)."""
import datetime as dt
import json
import subprocess
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import DATA
from .util import http_get, log

CACHE = DATA / "splits"
ALL = CACHE / "all.json"
CAL = CACHE / "_calendar.json"
_LOCK = threading.Lock()
_MEM: dict = {}


def _load() -> dict:
    if "a" not in _MEM:
        try:
            _MEM["a"] = json.loads(ALL.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _MEM["a"] = {}
    return _MEM["a"]


def _save(a: dict) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    try:                                                      # another run (backfill + scheduled collect) may have saved meanwhile: keep the newer of each
        disk = json.loads(ALL.read_text(encoding="utf-8"))
        for t, r in disk.items():
            if t not in a or r.get("f", "") > a[t].get("f", ""):
                a[t] = r
    except (OSError, ValueError):
        pass
    tmp = ALL.with_suffix(".tmp")
    tmp.write_text(json.dumps(a, separators=(",", ":")), encoding="utf-8")
    tmp.replace(ALL)


def _day(ts) -> str:
    return (dt.datetime(1970, 1, 1) + dt.timedelta(seconds=int(ts))).date().isoformat()   # works for pre-1970 dates on Windows too


def fetch(t: str) -> dict:
    """{"s": [[date, new, old], ...] oldest first, "first": first trading date}."""
    sym = t.replace(".", "-")                                   # BRK.B -> BRK-B (Yahoo's spelling)
    j = json.loads(http_get("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym) +
                            "?range=max&interval=3mo&events=split", timeout=30))
    res = (j.get("chart") or {}).get("result") or [{}]
    r0 = res[0] or {}
    ev = (r0.get("events") or {}).get("splits") or {}
    rows = []
    for v in ev.values():
        n, d = v.get("numerator"), v.get("denominator")
        if not n or not d or n == d:
            continue
        rows.append([_day(v["date"]), round(float(n), 4), round(float(d), 4)])
    rows.sort()
    ft = (r0.get("meta") or {}).get("firstTradeDate")
    return {"s": rows, "first": _day(ft) if ft else None}


def calendar(max_age_h: float = 6) -> list:
    """[[ticker, effective date, new, old, name]] from Nasdaq's splits calendar (upcoming and recent)."""
    try:
        c = json.loads(CAL.read_text(encoding="utf-8"))
        if time.time() - c.get("ts", 0) < max_age_h * 3600:
            return c["rows"]
    except (OSError, ValueError):
        c = {}
    try:
        raw = subprocess.run(["curl", "-s", "--max-time", "30", "-A", "Mozilla/5.0", "-H", "Accept: application/json",
                              "https://api.nasdaq.com/api/calendar/splits"], capture_output=True, timeout=45).stdout
        out = []
        for r in ((json.loads(raw).get("data") or {}).get("rows") or []):
            try:
                a, b = [float(x) for x in str(r.get("ratio", "")).replace(" ", "").split(":")]
                m, d, y = str(r["executionDate"]).split("/")
                out.append([r["symbol"].upper(), f"{y}-{int(m):02d}-{int(d):02d}", a, b, r.get("name") or ""])
            except (ValueError, KeyError):
                continue
        CACHE.mkdir(parents=True, exist_ok=True)
        CAL.write_text(json.dumps({"ts": time.time(), "rows": out}), encoding="utf-8")
        return out
    except Exception as e:  # noqa: BLE001
        log(f"splits: Nasdaq calendar failed: {e}")
        return c.get("rows") or []


def run(tickers: list[str], per_run: int = 400, max_age_days: int = 60, budget_s: int = 240) -> int:
    """Check the stalest tickers (never-checked first, then oldest) and every ticker whose calendar split just happened."""
    a = _load()
    today = dt.date.today().isoformat()
    cal = calendar()
    due = []
    for t, d, *_ in cal:                                      # a split on the calendar that has now happened: re-check soon
        rec = a.get(t)
        if t in tickers and d <= today and (not rec or (rec.get("f", "") <= d and rec.get("f") != today)):
            due.append(t)
    cutoff = (dt.date.today() - dt.timedelta(days=max_age_days)).isoformat()
    stale = sorted((t for t in tickers if t not in due and (t not in a or a[t].get("f", "") < cutoff)),
                   key=lambda t: (t in a, (a.get(t) or {}).get("f", "")))
    todo = (due + stale)[:per_run]
    if not todo:
        log(f"splits: all {len(a)} tickers current")
        return len(a)
    t_end = time.time() + budget_s
    done, fails = [0], [0]

    def one(t):
        if time.time() > t_end:
            return
        try:
            rec = fetch(t)
        except Exception as e:  # noqa: BLE001
            fails[0] += 1
            if "404" in str(e):                               # not on Yahoo: remember it so it isn't retried every run
                rec = {"s": [], "first": None, "nf": 1}
            else:
                return
        rec["f"] = today
        with _LOCK:
            a[t] = rec
            done[0] += 1
        time.sleep(0.25)

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, todo))
    _save(a)
    with_splits = sum(1 for r in a.values() if r.get("s"))
    log(f"splits: {done[0]} checked ({fails[0]} failed), {len(a)} of {len(tickers)} tickers done, {with_splits} have split")
    return len(a)


def card(t: str) -> dict | None:
    """The compact record for one ticker's search card: newest split first, an upcoming split if one is announced,
    and how many shares one share from before the first split has become."""
    rec = _load().get(t)
    up = None
    if "cal" not in _MEM:
        try:
            _MEM["cal"] = json.loads(CAL.read_text(encoding="utf-8"))["rows"]
        except (OSError, ValueError, KeyError):
            _MEM["cal"] = []
    today = dt.date.today().isoformat()
    for ct, d, n, o, _name in _MEM["cal"]:
        if ct == t and d >= today:
            up = [d, n, o]
    if not rec and not up:
        return None
    rows = [r for r in (rec or {}).get("s") or [] if not up or r[0] != up[0]]
    out = {"s": list(reversed(rows)), "first": (rec or {}).get("first")}
    if up:
        out["up"] = up
    if rows:
        f = 1.0
        for _d, n, o in rows:
            f *= n / o
        out["x"] = round(f, 6)                                # 1 share before the first split = x shares today
    if rec and rec.get("nf"):
        out["nf"] = 1
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(fetch(sys.argv[1] if len(sys.argv) > 1 else "AAPL")))
