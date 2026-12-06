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
            (192, "JOLTS job openings", "jobs"), (53, "GDP", "gdp"), (54, "PCE inflation (Personal Income & Outlays)", "pce"),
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


def releases(days: int = 75) -> list[dict]:
    today = dt.date.today()
    out = []
    for rid, name, kind in RELEASES:
        try:
            s = _fetch(f"https://fred.stlouisfed.org/releases/calendar?rid={rid}&vs={today}&ve={today + dt.timedelta(days=days)}")
        except Exception as e:  # noqa: BLE001
            log(f"hearings: FRED {rid} failed ({str(e)[:60]})"); continue
        s = re.sub(r"<script.*?</script>|<style.*?</style>", "", s, flags=re.S)
        day = None
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", s, re.S):
            cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]
            cells = [c for c in cells if c]
            if len(cells) == 1:
                try:
                    day = dt.datetime.strptime(re.sub(r"\s+", " ", cells[0]), "%A %B %d, %Y").date()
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


def run() -> int:
    cache = {}
    if CACHE.exists():
        try:
            cache = json.loads(CACHE.read_text(encoding="utf-8"))
        except ValueError:
            cache = {}
    today = dt.date.today().isoformat()
    rel = cache.get("rel") or {}
    if not rel.get("at") or (dt.datetime.now() - dt.datetime.fromisoformat(rel["at"])).total_seconds() > 6 * 3600:
        got = [e for e in releases() if e["kind"] != "fomc"] + fomc()
        if got:
            rel = cache["rel"] = {"at": dt.datetime.now().isoformat(), "ev": got}
    cal = [e for e in rel.get("ev") or [] if e["date"] >= today]
    hear = [e for e in senate() + house(cache) if e["date"] >= today]
    live, recent = videos()
    nws = news()
    CACHE.write_text(json.dumps(cache), encoding="utf-8")
    events = sorted(cal + hear, key=lambda e: (e["date"], e.get("time") or "99:99"))
    OUT.write_text(json.dumps({"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "events": events,
                               "live": live, "videos": recent, "news": nws}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"hearings: {len(cal)} economic releases, {len(hear)} hearings, {len(live)} live streams, {len(recent)} videos, {len(nws)} news")
    return len(events)


if __name__ == "__main__":
    print(run())
