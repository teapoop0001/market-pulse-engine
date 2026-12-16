"""Congress & Macro: the Hearings tab (and the Congress & Macro card in Sections).

What's coming and what's live, all from public sources with an honest client name:
  - Economic calendar: St. Louis Fed's FRED release calendar, per release - CPI, PPI, the jobs report, JOLTS, GDP, PCE
    inflation, retail sales, and FOMC rate decisions (FRED lists times in Central; shown here in Eastern).
  - Senate committee hearings: senate.gov's official schedule feed (committee, time, room, title, video page).
  - House committee hearings: docs.house.gov's committee calendar, this week and next (committee, time, title).
  - Video: the newest uploads of official channels (Federal Reserve, C-SPAN, committee channels) from YouTube's public
    feeds, and whether each channel is live right now; the app plays them inside the page (youtube-nocookie embed).
  - News: Google News on upcoming hearings, testimony and Fed decisions.
Runs on the PC and in the cloud every 15 minutes (cheap: ~30 small requests; House event titles are cached).
Output: app/data/hearings.json."""
import datetime as dt
import html
import json
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

from . import DATA, ROOT
from .util import http_get, log

OUT = ROOT / "app" / "data" / "hearings.json"
CACHE = DATA / "hearings_cache.json"
UA = "MarketPulse/2.0 (personal research)"
RELEASES = [(10, "CPI inflation report", "cpi"), (46, "PPI (producer prices)", "ppi"), (50, "Jobs report (Employment Situation)", "jobs"),
            (192, "JOLTS job openings", "jolts"), (53, "GDP", "gdp"), (54, "PCE inflation (Personal Income & Outlays)", "pce"),
            (9, "Retail sales", "retail"), (101, "FOMC rate decision", "fomc")]
CHANNELS = [("UCAzhpt9DmG6PnHXjmJTvRGQ", "Federal Reserve"), ("UCb--64Gl51jIEVE-GLDAVTg", "C-SPAN"),
            ("UCi6sKh3oge9egY2YjOQjpMg", "Senate Banking Committee"), ("UCwdt34DXqAsa1ImIHSiJwbw", "Senate Finance Committee"),
            ("UC2b4xyGBRcm2mcMgEuUELow", "Senate Commerce Committee"), ("UCtjuBLwvaAKBxmQQwI81l9Q", "Senate Budget (Democrats)"),
            ("UCOjIiJamB36myEojrsma2Cg", "House Judiciary"), ("UC8FSgDMEzdK7j3lsQ4G4L0A", "House Ways and Means (Republicans)"),
            ("UCUqQu4fqZ7wl_Fsrw_ThPxg", "House Appropriations (Republicans)"), ("UCHPaSWprI94UTePSMv0tqnw", "House Budget (Republicans)"),
            ("UCHdykx4GTSsJq0YRZphzrPA", "House Oversight"), ("UCCbD3bkHRcwiBsaL1lWE_QQ", "Energy & Commerce (Democrats)"),
            ("UC2TRkfB3ejxdTSyR08cI08Q", "House Armed Services (Republicans)")]
NEWS_Q = ['"congressional hearing"', '"testify before" Congress', '"Senate hearing"', '"House hearing"', 'Fed chair testimony Congress', 'FOMC meeting']


def _text(b: bytes) -> str:
    """UTF-8, or Windows-1252 for pages that say UTF-8 but aren't (House event pages: curly quotes came out as "?")."""
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp1252", "replace")


def _hm(t: str) -> str:
    """'03:00 PM' / '14:00:00' -> '15:00' / '14:00'"""
    t = (t or "").strip()
    for f in ("%I:%M %p", "%H:%M:%S", "%H:%M"):
        try:
            return dt.datetime.strptime(t, f).strftime("%H:%M")
        except ValueError:
            continue
    return ""


def _fetch(url: str, timeout: int = 40) -> str:
    """Python's own client first; curl (ships with Windows and Linux) when a site stalls on it (FRED does)."""
    try:
        if "stlouisfed.org" in url:
            raise RuntimeError("FRED: straight to curl")
        r = http_get(url, timeout=min(timeout, 20), tries=1, ua=UA)
        return _text(r) if isinstance(r, (bytes, bytearray)) else r
    except Exception:  # noqa: BLE001
        import shutil
        import subprocess
        curl = shutil.which("curl") or r"C:\Windows\System32\curl.exe"
        r = subprocess.run([curl, "-s", "-L", "--max-time", str(timeout), "-A", UA, url], capture_output=True, timeout=timeout + 10)
        if r.returncode != 0 or not r.stdout:
            raise RuntimeError(f"curl failed ({r.returncode})")
        return _text(r.stdout)


def releases(vs: dt.date | None = None, ve: dt.date | None = None) -> list[dict]:
    today = dt.date.today()
    vs = vs or today
    ve = ve or today + dt.timedelta(days=75)
    out = []
    for rid, name, kind in RELEASES:
        try:
            s = _fetch(f"https://fred.stlouisfed.org/releases/calendar?rid={rid}&vs={vs}&ve={ve}")
        except Exception as e:  # noqa: BLE001
            log(f"hearings: FRED {rid} failed ({str(e)[:60]})"); continue
        s = re.sub(r"<script.*?</script>|<style.*?</style>", "", s, flags=re.S)
        day = None
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", s, re.S):
            cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
            cells = [c for c in cells if c]
            if len(cells) == 1:
                try:
                    day = dt.datetime.strptime(re.sub(r"\s+", " ", re.sub(r"\s*(Updated|Revised|New)\s*$", "", cells[0])), "%A %B %d, %Y").date()
                except ValueError:
                    pass
            elif len(cells) >= 2 and day and re.match(r"\d{1,2}:\d\d [ap]m", cells[0]):
                t = dt.datetime.strptime(cells[0], "%I:%M %p") + dt.timedelta(hours=1)          # Central -> Eastern
                out.append({"date": day.isoformat(), "time": t.strftime("%H:%M"), "title": name, "kind": kind, "src": "FRED",
                            "url": f"https://fred.stlouisfed.org/releases/calendar?rid={rid}"})
        time.sleep(0.8)
    return out


MONTHS = {m: i + 1 for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"])}


def fomc() -> list[dict]:
    """FOMC meetings from the Fed's own calendar: the decision comes at 2:00 pm ET on the last day; * = new projections + press conference."""
    try:
        s = _fetch("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm")
    except Exception as e:  # noqa: BLE001
        log(f"hearings: FOMC calendar failed ({str(e)[:60]})"); return []
    out, y0 = [], dt.date.today().year
    for y in (y0, y0 + 1):
        i = s.find(f"{y} FOMC Meetings")
        if i < 0:
            continue
        j = s.find(f"{y - 1} FOMC Meetings", i)
        seg = s[i: j if j > 0 else i + 40000]
        for mon, days in re.findall(r"fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<", seg, re.S):
            m = re.match(r"(\d+)(?:-(\d+))?(\*)?", days.strip())
            mo = MONTHS.get(mon.split("/")[-1].strip())
            if not m or not mo:
                continue
            last = int(m.group(2) or m.group(1))
            if "/" in mon:                                   # a meeting that runs across two months ("Apr/May 30-1")
                mo = MONTHS.get(mon.split("/")[-1].strip())
            try:
                day = dt.date(y, mo, last)
            except ValueError:
                continue
            out.append({"date": day.isoformat(), "time": "14:00", "kind": "fomc", "src": "Federal Reserve",
                        "title": "FOMC rate decision" + (" + new projections, press conference" if m.group(3) else " + press conference"),
                        "url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"})
    return out


def senate() -> list[dict]:
    try:
        root = ET.fromstring(_fetch("https://www.senate.gov/general/committee_schedules/hearings.xml").encode("utf-8"))
    except Exception as e:  # noqa: BLE001
        log(f"hearings: senate feed failed ({str(e)[:60]})"); return []
    out = []
    for m in root.iter("meeting"):
        g = lambda k: (m.findtext(k) or "").strip()  # noqa: E731
        if not g("committee") or "No committee hearings" in g("matter"):
            continue
        out.append({"date": g("date_iso_8601"), "time": _hm(g("time")), "title": re.sub(r"\s+", " ", g("matter"))[:400], "committee": g("committee"),
                    "type": g("type"), "room": g("room"), "chamber": "Senate", "kind": "hearing",
                    "url": g("video_url") or "https://www.senate.gov/committees/hearings_meetings.htm"})
    return out


def house(cache: dict, max_titles: int = 40) -> list[dict]:
    out, fetched = [], 0
    today = dt.date.today()
    for wk in (0, 1):
        start = today - dt.timedelta(days=today.weekday() + 1) + dt.timedelta(days=7 * wk)        # Sunday-to-Saturday weeks
        end = start + dt.timedelta(days=6)
        url = f"https://docs.house.gov/Committee/Calendar/ByWeek.aspx?WeekOf={start:%m%d%Y}_{end:%m%d%Y}"
        try:
            s = _fetch(url)
        except Exception as e:  # noqa: BLE001
            log(f"hearings: house week failed ({str(e)[:60]})"); continue
        pos = 0
        days = [(m.start(), m.group(1)) for m in re.finditer(r"ByDay\.aspx\?DayID=(\d{8})", s)]
        for m in re.finditer(r"<span title='([^']*)'><b>[^<]*</b></span>&nbsp;<i class='icon-time'></i>&nbsp;([^&]*)&nbsp;\[<a id='eventID(\d+)'", s):
            d = None
            for p, did in days:
                if p < m.start():
                    d = did
            if not d:
                continue
            day = dt.date(int(d[4:]), int(d[:2]), int(d[2:4]))
            ev = m.group(3)
            title = (cache.get("house") or {}).get(ev)
            if title is None and fetched < max_titles:
                try:
                    e = _fetch(f"https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID={ev}")
                    tm = re.search(r'<h1[^>]*class="[^"]*meetingTitle[^"]*"[^>]*>(.*?)</h1>', e, re.S) or re.search(r"<h1[^>]*>(.*?)</h1>", e, re.S)
                    title = html.unescape(re.sub(r"<[^>]+>|\s+", " ", tm.group(1))).strip() if tm else ""
                    vid = re.search(r'href="(https?://(?:www\.)?youtube\.com/[^"]+|https?://youtu\.be/[^"]+)"', e)
                    cache.setdefault("house", {})[ev] = title
                    if vid:
                        cache.setdefault("hvid", {})[ev] = html.unescape(vid.group(1))
                    fetched += 1; time.sleep(0.5)
                except Exception:  # noqa: BLE001
                    title = ""
            try:
                hm = dt.datetime.strptime(m.group(2).strip(), "%I:%M %p").strftime("%H:%M")
            except ValueError:
                hm = ""
            out.append({"date": day.isoformat(), "time": hm, "title": title or m.group(1), "committee": html.unescape(m.group(1)), "chamber": "House",
                        "kind": "hearing", "url": f"https://docs.house.gov/Committee/Calendar/ByEvent.aspx?EventID={ev}",
                        "yt": (cache.get("hvid") or {}).get(ev)})
        time.sleep(0.6)
    return out


def videos() -> tuple[list[dict], list[dict]]:
    """(live now, recent uploads) across the official channels."""
    live, recent = [], []
    for cid, name in CHANNELS:
        try:
            s = _fetch(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}")
            ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015", "m": "http://search.yahoo.com/mrss/"}
            root = ET.fromstring(s.encode("utf-8"))
            for e in root.findall("a:entry", ns)[:6]:
                vid = e.findtext("yt:videoId", default="", namespaces=ns)
                recent.append({"id": vid, "title": e.findtext("a:title", default="", namespaces=ns), "ch": name,
                               "at": e.findtext("a:published", default="", namespaces=ns)})
        except Exception as e:  # noqa: BLE001
            log(f"hearings: {name} feed failed ({str(e)[:50]})")
        try:                                           # live right now? the channel's /live page plays the stream if there is one
            p = _fetch(f"https://www.youtube.com/channel/{cid}/live", timeout=30)
            if '"isLiveNow":true' in p or '"isLive":true' in p:
                vm = re.search(r'"videoDetails":\{"videoId":"([\w-]{11})","title":"((?:[^"\\]|\\.)*)"', p)
                if vm:
                    live.append({"id": vm.group(1), "title": json.loads('"' + vm.group(2) + '"'), "ch": name})
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.7)
    recent.sort(key=lambda v: v["at"], reverse=True)
    return live, recent[:40]


def news() -> list[dict]:
    from .sources import parse_feed
    seen, out = set(), []
    for q in NEWS_Q:
        try:
            items = parse_feed(http_get("https://news.google.com/rss/search?q=" + urllib.parse.quote(f"{q} when:7d") + "&hl=en-US&gl=US&ceid=US:en"))
        except Exception:  # noqa: BLE001
            continue
        for a in items[:15]:
            t = a["title"]
            if a["source"] and t.endswith(" - " + a["source"]):
                t = t[: -len(a["source"]) - 3]
            k = re.sub(r"\W+", " ", t.lower())[:80]
            if k in seen:
                continue
            seen.add(k)
            out.append({"t": t, "u": a["link"], "s": a["source"], "at": a["published"].isoformat() if a.get("published") else ""})
        time.sleep(0.4)
    out.sort(key=lambda a: a["at"], reverse=True)
    return out[:60]


# ------------------------------------------------------------ the trading calendar (Hearings > Calendar)
# volatility level per event: 2 = extreme (two dots), 1 = moderate (one dot), 0 = lighter (a hollow dot)
LEVEL = {"fomc": 2, "cpi": 2, "jobs": 2, "quad": 2, "pce": 1, "ppi": 1, "gdp": 1, "retail": 1, "opex": 1, "fedtest": 1, "jolts": 0, "hearing": 0, "half": 0}


def _nth(y: int, m: int, wd: int, n: int) -> dt.date:
    """n-th weekday wd (Mon=0) of a month; n = -1 for the last one."""
    if n > 0:
        d = dt.date(y, m, 1)
        return d + dt.timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))
    d = (dt.date(y, m + 1, 1) if m < 12 else dt.date(y + 1, 1, 1)) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - wd) % 7)


def _easter(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mo = (h + l - 7 * m + 114) // 31
    return dt.date(y, mo, (h + l - 7 * m + 114) % 31 + 1)


def market_days(y: int) -> tuple[dict, dict]:
    """NYSE holidays {date: name} and early closes {date: name} for a year (the exchange's standard rules)."""
    def obs(d):                                       # Saturday -> Friday before, Sunday -> Monday after
        return d - dt.timedelta(days=1) if d.weekday() == 5 else d + dt.timedelta(days=1) if d.weekday() == 6 else d
    hol = {obs(dt.date(y, 1, 1)): "New Year's Day", _nth(y, 1, 0, 3): "Martin Luther King Jr. Day", _nth(y, 2, 0, 3): "Presidents' Day",
           _easter(y) - dt.timedelta(days=2): "Good Friday", _nth(y, 5, 0, -1): "Memorial Day", obs(dt.date(y, 6, 19)): "Juneteenth",
           obs(dt.date(y, 7, 4)): "Independence Day", _nth(y, 9, 0, 1): "Labor Day", _nth(y, 11, 3, 4): "Thanksgiving", obs(dt.date(y, 12, 25)): "Christmas"}
    hol = {d: n for d, n in hol.items() if d.year == y}
    half = {}
    for d, n in ((dt.date(y, 7, 3), "Early close (1 pm ET) before Independence Day"), (_nth(y, 11, 3, 4) + dt.timedelta(days=1), "Early close (1 pm ET) after Thanksgiving"),
                 (dt.date(y, 12, 24), "Early close (1 pm ET) on Christmas Eve")):
        if d.weekday() < 5 and d not in hol:
            half[d] = n
    return hol, half


def yearcal(rel: list[dict], hear: list[dict]) -> dict:
    """{"from", "to", "days": {date: {"lv": 0-2, "x": [[title, level, kind]], "closed": name}}} for this year and next."""
    y = dt.date.today().year
    days: dict = {}

    def add(d, title, kind, lv=None):
        e = days.setdefault(d, {"lv": -1, "x": []})
        lv = LEVEL.get(kind, 0) if lv is None else lv
        if not any(x[0] == title for x in e["x"]):
            e["x"].append([title, lv, kind])
        e["lv"] = max(e["lv"], lv)
    for e in rel:
        add(e["date"], e["title"] + (" · " + _ampm(e.get("time")) if e.get("time") else ""), e["kind"])
    for yy in (y, y + 1):
        hol, half = market_days(yy)
        for d, n in hol.items():
            days.setdefault(d.isoformat(), {"lv": -1, "x": []})["closed"] = n
        for d, n in half.items():
            add(d.isoformat(), n, "half")
        for m in range(1, 13):                        # monthly options expiration: the third Friday (Thursday if that Friday is a holiday)
            d = _nth(yy, m, 4, 3)
            if d in hol:
                d -= dt.timedelta(days=1)
            quad = m in (3, 6, 9, 12)
            add(d.isoformat(), "Quad witching: stock, index and futures options and futures expire" if quad else "Monthly options expiration", "quad" if quad else "opex")
    for h in hear:
        fed = re.search(r"Federal Reserve|monetary policy|Powell|Fed Chair", (h.get("title") or "") + " " + (h.get("committee") or ""), re.I)
        add(h["date"], (h.get("chamber") or "") + " · " + (h.get("committee") or "") + ": " + (h.get("title") or "")[:140], "fedtest" if fed else "hearing")
    for d in days.values():
        d["x"].sort(key=lambda x: -x[1])
    return {"from": f"{y}-01-01", "to": f"{y + 1}-12-31", "days": dict(sorted(days.items()))}


def _ampm(t: str) -> str:
    try:
        return dt.datetime.strptime(t, "%H:%M").strftime("%I:%M %p").lstrip("0") + " ET"
    except ValueError:
        return ""


def with_official(ev: list[dict]) -> list[dict]:
    """FRED's dates plus every official date FRED didn't give us (release_dates.OFFICIAL), so CPI, the jobs report and the rest
    are always on the calendar - in the cloud (which can't reach FRED) and for next year (published by the agencies first)."""
    from .release_dates import OFFICIAL
    names = {kind: name for _, name, kind in RELEASES}
    have = {(e["date"], e["kind"]) for e in ev}
    out = list(ev)
    for kind, dates in OFFICIAL.items():
        for s in dates:
            d, t = s.split()
            if (d, kind) not in have:
                out.append({"date": d, "time": t, "title": names[kind], "kind": kind, "src": "official schedule",
                            "url": f"https://fred.stlouisfed.org/releases/calendar?rid={next(r for r, _, k in RELEASES if k == kind)}"})
    return sorted(out, key=lambda e: (e["date"], e.get("time") or ""))


def run() -> int:
    cache = {}
    if CACHE.exists():
        try:
            cache = json.loads(CACHE.read_text(encoding="utf-8"))
        except ValueError:
            cache = {}
    today = dt.date.today().isoformat()
    rel = cache.get("rel") or {}
    if not rel.get("at") or (dt.datetime.now() - dt.datetime.fromisoformat(rel["at"])).total_seconds() > 3 * 86400 or rel.get("v") != 2:
        y = dt.date.today().year                     # the whole of this year and next: the trading calendar (filled in as dates come out)
        got = [e for e in releases(dt.date(y, 1, 1), dt.date(y + 1, 12, 31)) if e["kind"] != "fomc"] + fomc()
        if got:
            rel = cache["rel"] = {"at": dt.datetime.now().isoformat(), "ev": got, "v": 2}
    rel_ev = with_official(rel.get("ev") or [])
    cal = [e for e in rel_ev if e["date"] >= today]
    hear = [e for e in senate() + house(cache) if e["date"] >= today]
    live, recent = videos()
    nws = news()
    CACHE.write_text(json.dumps(cache), encoding="utf-8")
    events = sorted(cal + hear, key=lambda e: (e["date"], e.get("time") or "99:99"))
    yc = yearcal(rel_ev, hear)
    OUT.write_text(json.dumps({"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "events": events, "cal": yc,
                               "live": live, "videos": recent, "news": nws}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"hearings: {len(cal)} economic releases, {len(hear)} hearings, {len(live)} live streams, {len(recent)} videos, {len(nws)} news")
    return len(events)


if __name__ == "__main__":
    print(run())
