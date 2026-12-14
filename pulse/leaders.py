"""Leadership for the Invest search: who runs the company, where they came from, and how the companies they came
from did - while they were there and after they left - against the S&P 500.

Sources (found with precise digging, 2026-11-29; all public, no login):
  - Yahoo Finance quoteSummary assetProfile.companyOfficers: the CEO's name, title, age and total pay. (Some listings,
    e.g. NVDA, return no officers; then the name comes from the proxy statement.)
  - SEC EDGAR: data.sec.gov/submissions/CIK##########.json -> the latest DEF 14A (proxy statement), whose director and
    executive biographies are written by the company itself: when the CEO started, earlier employers and roles,
    education. www.sec.gov/files/company_tickers.json maps tickers to CIKs and is also used to recognise which earlier
    employers are listed today. (sec.gov needs a contact e-mail in the User-Agent; the user approved it, sec.gov only.)
  - Wikipedia REST API (en.wikipedia.org/api/rest_v1/page/summary/<name>): a short public bio for well-known CEOs,
    used only when it clearly refers to this company's CEO.
  - Wikidata was tested and left out: its CEO and employer records are incomplete and sometimes wrong.
  - Yahoo chart (v8/finance/chart, monthly, adjusted): stock returns of earlier employers during and after the CEO's
    time there, and of this company since the CEO took over, each next to SPY over the same months.

2026-11-29 (v2, "ai2"): every listed stock gets researched, not just the biggest. Foreign companies (no proxy) use the
biographies in their SEC annual report (20-F / 40-F), then the 10-K's executive-officer list; Wikipedia gives the full
career sections, not just the summary; names lose degree letters before matching. Extra facts per CEO, still only from
the texts: where they are from, notable achievements / innovations / turnarounds / controversies, and what happened to
each earlier company (acquired, listed, went bankrupt...). Backfill everything: python -m pulse.leaders --backfill

Career facts are pulled out of the biography text by Claude when the claude CLI is available (local runs), told to use
only what the text says; otherwise a simpler pattern reader is used. Nothing is invented: every company and year shown
comes from the proxy or Wikipedia text, which the card links to.

A proxy statement comes once a year, so each ticker is refreshed every 30 days; each run researches up to leaders_per_run
companies, half of them ones never researched before (biggest first).
Output: app/data/ceo/<0-39>.json shards, loaded by the app only when a card's Leadership section is opened."""
import datetime as dt
import html
import json
import os
import re
import threading
import time
import urllib.parse

from . import DATA, ROOT
from .util import http_get, log

CACHE = DATA / "leaders"
OUT = ROOT / "app" / "data" / "ceo"
SHARDS = 40
WIKI_UA = "MarketPulse/2.0 (personal research)"
SEC_FILES = {}


def shard_of(key: str) -> int:      # same hash as the app's shardOf()
    h = 0
    for i, ch in enumerate(key):
        h = (h + (i + 1) * ord(ch)) % 100003
    return h % SHARDS


# ------------------------------------------------------------ SEC
_SEC_LOCK = threading.Lock()
_SEC_LAST = [0.0]


def _sec(url: str, ua: str) -> bytes:
    with _SEC_LOCK:                  # well under the SEC's 10 requests a second, across all threads
        wait = _SEC_LAST[0] + 0.15 - time.time()
        if wait > 0:
            time.sleep(wait)
        _SEC_LAST[0] = time.time()
    return http_get(url, timeout=60, ua=ua)


CRED = {"phd", "mba", "jd", "cfa", "cpa", "lca", "cga", "cma", "fca", "aca", "llb", "llm", "md", "cmt", "peng", "ba", "bs", "ms", "bsc", "msc", "beng", "meng", "emba", "gaicd",
        "graddipfin", "fca", "aca", "ca", "llb", "llm", "md", "dba", "hon", "preng", "obe", "cbe", "kbe", "frs", "freng", "esq",
        "cfp", "frm", "ceng", "mphil", "dphil", "ma", "bcom", "mcom", "bba", "facc", "cma", "cia", "cisa", "pe"}


def clean_name(name: str) -> str:
    """'Lisa T. Su Ph.D.' -> 'Lisa T. Su'; 'Engineer Leonardo ...' -> 'Leonardo ...'; drops honorifics and degrees."""
    n = re.sub(r"\([^)]*\)", " ", name or "")
    n = re.sub(r"\s+", " ", n).strip()
    n = re.sub(r"^(Mr|Ms|Mrs|Dr|Prof|Sir|Dame|Engineer|Eng|Ing|Lic)\.?\s+", "", n, flags=re.I)
    n = n.split(",")[0]                                  # "Name, CPA" / "Name B.A., M.B.A."
    words = n.split()
    while len(words) > 2 and re.sub(r"[^a-z]", "", words[-1].lower()) in CRED:
        words.pop()
    return " ".join(words).strip(" ,")


def _tickers(ua: str) -> dict:
    if "t" not in SEC_FILES:
        f = CACHE / "_company_tickers.json"
        if not f.exists() or time.time() - f.stat().st_mtime > 7 * 86400:
            f.write_bytes(_sec("https://www.sec.gov/files/company_tickers.json", ua))
        SEC_FILES["t"] = json.loads(f.read_text(encoding="utf-8"))
    return SEC_FILES["t"]


NOISE = re.compile(r"\b(the|inc|incorporated|corp|corporation|co|company|ltd|limited|plc|llc|lp|holdings?|group|sa|ag|nv|se|de|del|new)\b")


def norm(name: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower().replace("&", " and "))
    return re.sub(r"\s+", " ", NOISE.sub(" ", s)).strip()


def _name_index(ua: str) -> dict:
    if "n" not in SEC_FILES:
        idx = {}
        for v in _tickers(ua).values():
            k = norm(v["title"])
            if k and k not in idx:            # first row = the main share class
                idx[k] = v["ticker"]
        SEC_FILES["n"] = idx
    return SEC_FILES["n"]


def listed_ticker(company: str, ua: str) -> str | None:
    """Ticker for an earlier employer if it is a US-listed company today (by its name, or a bare ticker like 'AMD')."""
    if not company:
        return None
    idx = _name_index(ua)
    k = norm(company)
    if k in idx:
        return idx[k]
    if re.fullmatch(r"[A-Z]{2,5}", company.strip()):
        for v in _tickers(ua).values():
            if v["ticker"] == company.strip():
                return v["ticker"]
    return None


def _cik(t: str, ua: str):
    return next((v["cik_str"] for v in _tickers(ua).values() if v["ticker"] == t.upper()), None)


def sec_docs(t: str, ua: str, forms=("DEF 14A", "20-F", "40-F", "10-K")):
    """Yields (plain text, url, filing date, form) for the latest filing of each form in order (lazy: stops when the
    caller has what it needs). Proxy first; 20-F / 40-F for foreign companies; the 10-K lists executive officers."""
    cik = _cik(t, ua)
    if not cik:
        return
    rec = json.loads(_sec("https://data.sec.gov/submissions/CIK%010d.json" % cik, ua))["filings"]["recent"]
    for want in forms:
        for i, form in enumerate(rec["form"]):
            if form == want:
                url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (cik, rec["accessionNumber"][i].replace("-", ""), rec["primaryDocument"][i])
                try:
                    raw = _sec(url, ua).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    break
                txt = html.unescape(re.sub(r"<[^>]+>", " ", raw))
                yield re.sub(r"\s+", " ", re.sub(r"[​ ]", " ", txt)), url, rec["filingDate"][i], form
                break


def proxy_text(t: str, ua: str) -> tuple[str, str, str] | None:
    """(plain text, url, filing date) of the latest DEF 14A, or None."""
    for txt, url, date, _form in sec_docs(t, ua, ("DEF 14A",)):
        return txt, url, date
    return None


CAREER = re.compile(r"(Prior to|prior to|previously|Previously|served as|joined|founded|co-founded|was (?:the )?(?:President|Chief|Senior|Executive|Vice)|"
                    r"degree|graduated|holds an?|received an?|B\.S\.|M\.B\.A|MBA|from \d{4} (?:to|until))")


def bio_from_proxy(txt: str, name: str) -> str:
    """The proxy passage that describes this person's career: from a sentence naming them up to where the next person's
    profile starts (another "Age:" / "Director Since" block), scored by the career facts in sentences about them."""
    parts = [p for p in re.split(r"[\s,.]+", re.sub(r"^(Mr|Ms|Mrs|Dr)\.?\s+", "", name)) if len(p) > 1 and p not in ("Jr", "Sr", "CPA", "III", "II", "None")]
    if not parts:
        return ""
    last = parts[-1]
    about = re.compile(r"\b(" + re.escape(last) + r"|He|She|His|Her)\b")
    best, score = "", 0
    for m in re.finditer(re.escape(last), txt):
        seg = txt[m.start(): m.start() + 3000]
        stop = re.search(r" Age:? \d{2}\b| Director Since|\u201cDirectors\u201d above| Executive Officers? (?:of|Who)", seg[200:])
        if stop:
            seg = seg[:200 + stop.start()]
        seg = seg[:2400]
        sents = re.split(r"(?<=[a-z0-9)\"\u2019]\.) (?=[A-Z])", seg)
        sc = sum(len(CAREER.findall(s)) for s in sents if about.search(s))
        sc += 2 if re.search(r"Chief Executive Officer|CEO|founded", seg[:600]) else 0
        sc -= 5 if "can be found" in seg[:300] else 0
        if sc > score:
            best, score = seg, sc
    st = best.rfind(parts[0], 0, 220) if parts[0] in best[:220] else 0
    return best[max(0, st):].strip() if score >= 3 else ""


def ceo_from_proxy(txt: str) -> str | None:
    for pat in (r"([A-Z][a-zA-Z.\-]+(?: [A-Z][a-zA-Z.\-]+){1,3}) (?:has served|has been|serves) as (?:our |the Company.s )?(?:co-founder, )?(?:President(?:,| and) )?Chief Executive Officer",
                r"([A-Z][a-zA-Z.\-]+(?: [A-Z][a-zA-Z.\-]+){1,3}) (?:co-)?founded [A-Z][\w]+ in \d{4} and has served[^.]{0,60}Chief Executive Officer",
                r"([A-Z][a-zA-Z.\-]+(?: [A-Z][a-zA-Z.\-]+){1,3}), (?:our )?(?:President and )?Chief Executive Officer"):
        m = re.search(pat, txt)
        nm = re.sub(r"^(None|Mr\.?|Ms\.?|Dr\.?)\s+", "", m.group(1)) if m else ""
        if m and not re.match(r"(The|Our|Each|Board|Company)\b", nm):
            return nm
    return None


# ------------------------------------------------------------ Yahoo
def officers(op, crumb, t: str) -> list:
    from .sources import _summary
    try:
        return _summary(op, crumb, t, "assetProfile").get("assetProfile", {}).get("companyOfficers", []) or []
    except Exception:  # noqa: BLE001
        return []


def pick_ceo(offs: list) -> dict | None:
    for o in offs:
        ti = (o.get("title") or "")
        if re.search(r"\bCEO\b|Chief Executive", ti) and not re.search(r"Former|Deputy|Division|Segment|Subsidiary", ti, re.I):
            return o
    return None


MONTHLY = {}


def monthly(sym: str) -> list:
    """[(yyyy-mm, adjusted close)] for the full listed history, monthly."""
    if sym not in MONTHLY:
        try:
            j = json.loads(http_get("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(sym) + "?range=max&interval=1mo", timeout=30))
            r = j["chart"]["result"][0]
            adj = (r.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose") or r["indicators"]["quote"][0]["close"]
            MONTHLY[sym] = [(dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m"), v) for ts, v in zip(r["timestamp"], adj) if v]
        except Exception:  # noqa: BLE001
            MONTHLY[sym] = []
        time.sleep(0.4)
    return MONTHLY[sym]


def first_month(sym: str) -> str | None:
    s = monthly(sym)
    return s[0][0] if s else None


def ret(sym: str, a: str, b: str | None) -> float | None:
    """Total return (%) from month a (yyyy-mm) to month b (or the latest). None if the stock wasn't listed then."""
    s = monthly(sym)
    if not s or a < s[0][0] or (b and b < a):
        return None
    pa = next((v for m, v in s if m >= a), None)
    pb = s[-1][1] if not b else next((v for m, v in reversed(s) if m <= b), None)
    if not pa or not pb:
        return None
    return round((pb / pa - 1) * 100, 1)


def _month(v, end: bool) -> str | None:
    """'2014' -> '2014-01' (or '2014-12' for an end), '2026-09' stays. None if not a year."""
    m = re.fullmatch(r"(\d{4})(?:-(\d{1,2}))?", str(v or "").strip())
    if not m:
        return None
    return f"{m.group(1)}-{int(m.group(2)):02d}" if m.group(2) else f"{m.group(1)}-{'12' if end else '01'}"


def perf(sym: str, y0, y1) -> dict | None:
    """Stock return during y0..y1 (to now if y1 is empty) and after y1, each next to SPY over exactly the same months.
    If the stock listed after y0, both are measured from its first listed month, and "from" says so."""
    a, b = _month(y0, False), _month(y1, True)
    if not a:
        return None
    f0 = first_month(sym)
    if not f0 or (b and b < f0):
        return None
    out = {}
    if a < f0:
        a = f0
        out["from"] = f0
    out["during"], out["spy"] = ret(sym, a, b), ret("SPY", a, b)
    if b:
        out["after"], out["spy_after"] = ret(sym, b, None), ret("SPY", b, None)
    return out if out.get("during") is not None or out.get("after") is not None else None


# ------------------------------------------------------------ Wikipedia
def wiki(name: str, company: str) -> dict | None:
    q = re.sub(r"^(Mr|Ms|Mrs|Dr)\.?\s+", "", name).strip()
    q = re.sub(r",? (Jr|Sr|II|III|CPA|Ph\.?D|J\.D)\.?,?", "", q)
    q = re.sub(r"\s+[A-Z]\.\s+", " ", " " + q + " ").strip()          # drop middle initials
    key = norm(company).split(" ")[0] if company else ""
    if not key:
        return None
    # the person's own page by name first (search ranks "Microsoft Corp chief executive" articles above the CEO's page),
    # then searches; every candidate must still name the company, so a namesake is never used
    short = re.sub(r"\b(Corp(oration)?|Inc|Co|Company|Ltd|plc|Holdings?|Group|N\.?V|S\.?A|AG|SE|LLC|L\.?P)\b\.?,?", "", company or "", flags=re.I).strip(" ,.")
    acro = "".join(w[0] for w in re.findall(r"[A-Za-z]+", short) if w[0].isupper()).lower()   # "Advanced Micro Devices" -> "amd"
    sur, tried = norm(q).split(" ")[-1], set()

    def page(ti):                                  # the page, if it's about this person at this company
        if ti in tried or sur not in norm(ti):     # must be about a person with this surname
            return None
        tried.add(ti)
        try:
            j = json.loads(http_get("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(ti.replace(" ", "_")), timeout=20, tries=1, ua=WIKI_UA))
        except Exception:  # noqa: BLE001
            return None
        ext, desc = j.get("extract") or "", j.get("description") or ""
        blob = norm(ext + " " + desc)
        if j.get("type") == "standard" and (key in blob or (len(acro) >= 3 and re.search(r"\b" + acro + r"\b", blob))):
            return {"text": ext[:900], "full": wiki_career(ti), "url": (j.get("content_urls") or {}).get("desktop", {}).get("page", "")}
        return None

    hit = page(q)                                  # one request for most people
    for query in (() if hit else (f"{q} {short}", f"{q} {company} chief executive")):
        try:
            s = json.loads(http_get("https://en.wikipedia.org/w/api.php?action=query&list=search&format=json&srlimit=3&srsearch=" +
                                    urllib.parse.quote(query), timeout=20, tries=1, ua=WIKI_UA))
        except Exception:  # noqa: BLE001
            continue
        for x in s.get("query", {}).get("search", []):
            hit = page(x["title"])
            if hit:
                break
        if hit:
            break
    return hit


KEEP_SEC = re.compile(r"career|business|early|life|education|tenure|leadership|professional|executive|founding|ceo|chief|"
                      r"controvers|recognition|awards|work|history|government|politic|investment|venture", re.I)
DROP_SEC = re.compile(r"personal|references|external|see also|notes|bibliography|further|filmography|works cited|honou?rs list", re.I)


def wiki_career(title: str) -> str:
    """Plain text of the article's intro plus its career / early-life / controversy sections, up to ~6,000 characters."""
    try:
        j = json.loads(http_get("https://en.wikipedia.org/w/api.php?action=query&prop=extracts&explaintext=1&exsectionformat=wiki&format=json&redirects=1&titles=" +
                                urllib.parse.quote(title), timeout=25, tries=1, ua=WIKI_UA))
        page = next(iter(j["query"]["pages"].values()))
        txt = page.get("extract") or ""
    except Exception:  # noqa: BLE001
        return ""
    parts = re.split(r"\n(=+ [^=\n]+ =+)\n", txt)
    out, keep = [parts[0].strip()], True
    for i in range(1, len(parts) - 1, 2):
        head = parts[i].strip("= ").strip()
        level = len(parts[i]) - len(parts[i].lstrip("="))
        if level <= 2:
            keep = bool(KEEP_SEC.search(head)) and not DROP_SEC.search(head)
        if keep and parts[i + 1].strip():
            out.append(head + ": " + parts[i + 1].strip())
    return re.sub(r"\s+\n", "\n", "\n".join(out))[:6000]


# ------------------------------------------------------------ career facts
PROMPT = """From the biography text below, extract this person's career as JSON. Use ONLY facts stated in the text; never add
companies, roles or years from your own knowledge. Unknown values are null.
Return exactly: {"ceo_since": "YYYY-MM" or "YYYY" or null, "founder": true/false, "prior": [{"company": "...", "role": "...", "from": year or null, "to": year or null}],
"education": ["degree, school", ...], "inside": [{"role": "...", "from": year or null}], "boards": ["other public company boards now", ...], "summary": "one plain sentence about their background"}
"prior" = roles at OTHER organisations before this company, most recent first, at most 6. "inside" = roles held at this company before becoming CEO, oldest first, at most 4.
"ceo_since" = when they became CEO here: "YYYY-MM" if the month is stated, else "YYYY" (the founding year if they founded it and have run it since).
Person: %s. Current company: %s.

TEXT:
%s
"""


PROMPT2 = """For each person below, extract their career as JSON from THAT PERSON'S TEXT ONLY. Use only facts the text states;
never add companies, roles, years, outcomes or achievements from your own knowledge. Unknown values are null / [].
Return a JSON array, one object per person in the same order, each exactly:
{"t": "<ticker given>", "ceo_since": "YYYY-MM" or "YYYY" or null, "founder": true/false,
 "origin": "where they are from / grew up / nationality, if stated (short)" or null,
 "prior": [{"company": "...", "role": "...", "from": year or null, "to": year or null,
            "outcome": "what happened to that company or their part of it, if the text says (e.g. 'acquired by Oracle in 2010', 'went public in 2004', 'filed for bankruptcy', 'revenue tripled')" or null}],
 "education": ["degree, school", ...], "inside": [{"role": "...", "from": year or null}], "boards": ["other public company boards now", ...],
 "highlights": ["notable things the text states: products or innovations they led, companies built or turned around, big deals, failures, controversies, awards", ...],
 "summary": "one or two plain sentences about who they are and their track record"}
"prior" = roles at OTHER organisations before this company, most recent first, at most 8. "inside" = roles at this company before becoming CEO, oldest first, at most 4.
"highlights" = at most 5, each under 25 words, concrete, from the text. "ceo_since" = when they became CEO here ("YYYY-MM" if the month is stated).
Some people also have a MANAGEMENT block: the company's other top executives, each with their own TEXT. For those, add
 "team": [{"name": "<as given>", "joined": year they joined this company or null, "prior": [{"company": "...", "role": "...", "from": year or null, "to": year or null}],
           "education": ["degree, school", ...], "inside": [{"role": "...", "from": year or null}], "summary": "one plain sentence on their background"}]
using ONLY that executive's own TEXT (same rules: nothing from your own knowledge; skip an executive whose text says nothing). "prior" at most 6, most recent first.
"""


def ai_extract_batch(items: list[dict]) -> dict:
    """items = [{"t", "name", "company", "text"}] -> {ticker: facts}. One Claude call for several people."""
    return ai_extract_batch2(items)[0]


def ai_extract_batch2(items: list[dict]) -> tuple[dict, bool]:
    """(facts by ticker, answered). answered = Claude replied (even with nothing usable or unreadable JSON); False only
    when there was no reply at all (usage limit, network, no Claude) - those are the ones worth retrying next run."""
    from .analysis import ask_claude, find_claude
    import os
    if not items or not find_claude() or os.environ.get("MP_LEADERS_NO_AI"):   # backfill without AI: basics now, AI later
        return {}, False
    def team_block(x):                            # the other top executives, each with the passage about them
        tm = [m for m in (x.get("team_src") or []) if m.get("bio")]
        return ("MANAGEMENT:\n" + "".join(f"- {m['name']} | {m.get('title') or ''}\n  TEXT: {m['bio'][:1400]}\n" for m in tm)) if tm else ""
    body = PROMPT2 + "".join(f"\n===== PERSON {k + 1}: ticker {x['t']} | {x['name']} | current company: {x['company']}\nTEXT:\n{x['text'][:8500]}\n" + team_block(x)
                             for k, x in enumerate(items))
    out = None
    for attempt in range(2):
        out = ask_claude(body, timeout=420)
        if out and "[" in out:
            break
        time.sleep(15)
    if not out:
        return {}, False
    arr = None                                    # the JSON array only: Claude sometimes adds notes (with brackets) after it
    for m in re.finditer(r"\[", out):
        try:
            arr, _end = json.JSONDecoder().raw_decode(out[m.start():])
        except ValueError:
            continue
        if isinstance(arr, list) and (not arr or isinstance(arr[0], dict)):
            break
        arr = None
    if arr is None:
        return {}, True
    res = {}
    by_t = {x["t"]: x for x in items}
    for j in arr if isinstance(arr, list) else []:
        x = by_t.get(str((j or {}).get("t") or "").upper()) if isinstance(j, dict) else None
        if not x:
            continue
        low = norm(x["text"])
        j["prior"] = [p for p in (j.get("prior") or []) if isinstance(p, dict) and p.get("company")
                      and norm(p["company"]).split(" ")[0] in low][:8]          # keep only companies the text names
        j["highlights"] = [str(h)[:220] for h in (j.get("highlights") or []) if h][:5]
        bios = {norm(m["name"]): norm(m.get("bio") or "") for m in (x.get("team_src") or [])}
        team = []
        for m in j.get("team") or []:
            if not isinstance(m, dict) or not m.get("name"):
                continue
            tb = bios.get(norm(m["name"])) or ""
            if not tb:
                continue
            m["prior"] = [p for p in (m.get("prior") or []) if isinstance(p, dict) and p.get("company") and norm(p["company"]).split(" ")[0] in tb][:6]
            team.append(m)
        j["team"] = team
        res[x["t"]] = j
    return res, True


def ai_extract(name: str, company: str, text: str) -> dict | None:
    from .analysis import ask_claude, find_claude
    if not find_claude():
        return None
    out = None
    for attempt in range(2):                    # one retry: a single failed call shouldn't fall back to the pattern reader
        out = ask_claude(PROMPT % (name, company, text[:5000]), timeout=180)
        if out and "{" in out:
            break
        time.sleep(20)
    if not out:
        return None
    m = re.search(r"\{.*\}", out, re.S)
    try:
        j = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(j, dict):
        return None
    low = text.lower()
    j["prior"] = [p for p in (j.get("prior") or []) if isinstance(p, dict) and p.get("company")
                  and norm(p["company"]).split(" ")[0] in norm(low)][:6]           # keep only companies the text names
    return j


def regex_extract(name: str, company: str, text: str) -> dict:
    prior, seen = [], set()
    pat = re.compile(r"(?:served|worked|was employed|was) as (?:the |a |an )?([A-Z][^,;.]{2,70}?) (?:at|of|with) ((?:[A-Z][\w&'\-]*\.?(?: |, )?){1,5})"
                     r"(?:[^.]{0,40}?(?:from|between) (\d{4})(?: to | until | and |\s*[-–]\s*)(\d{4}|present))?")
    for m in pat.finditer(text):
        co = m.group(2).strip(" ,")
        if norm(co) in seen or (company and norm(co) == norm(company)) or len(co) < 3:
            continue
        seen.add(norm(co))
        prior.append({"company": co, "role": m.group(1).strip(), "from": m.group(3), "to": None if (m.group(4) or "").startswith("p") else m.group(4)})
    since = re.search(r"Chief Executive Officer (?:since|in) (?:\w+ )?(\d{4})|(?:appointed|became|named) (?:as )?(?:our )?(?:President and )?Chief Executive Officer in (?:\w+ )?(\d{4})"
                      r"|founded \w+ in (\d{4})", text)
    edu = re.findall(r"(?:holds|received|earned) (?:an? |his |her )?((?:[A-Z][\w.]*\s?){1,6}(?:degree)?[^.]{0,60}? from (?:the )?[A-Z][\w ]{3,60})", text)
    return {"ceo_since": next((g for g in (since.groups() if since else []) if g), None), "founder": bool(re.search(r"\b(co-)?founded\b", text[:600])),
            "prior": prior[:6], "education": [e.strip() for e in edu[:3]], "boards": [], "summary": None}


MONTHS = {m: i + 1 for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september",
                                          "october", "november", "december"])}
CEO_T = r"(?:President and |Co-)?(?:Chief Executive Officer|CEO)"


def ceo_since_text(text: str, name: str = "") -> str | None:
    """When they became CEO, from the biography wording: 'has served as our CEO since March 2019', 'was appointed Chief
    Executive Officer in January 2020', 'became CEO in 2014', 'CEO (2018-present)', 'founded X in 1998 and has led it'."""
    if not text:
        return None
    pats = [CEO_T + r"[^.;]{0,80}?\bsince (?:(\w+) )?(?:\d{1,2}, )?(\d{4})",
            r"(?:appointed|named|became|promoted to|elected|assumed the role of|took over as)(?: as)?(?: our| the Company.s| its)?(?: President and)? " + CEO_T + r"[^.;]{0,60}?\bin (?:(\w+) )?(?:\d{1,2}, )?(\d{4})",
            r"(?:In|in|Since|since) (?:(\w+) )?(\d{4}),? (?:he|she|Mr\.? \w+|Ms\.? \w+)? ?(?:was appointed|became|was named|assumed)[^.;]{0,40}?" + CEO_T,
            CEO_T + r"[^.;]{0,30}?\((?:(\w+) )?(\d{4})\s*[-–]\s*(?:present|now|today)?\)",
            r"(?:co-)?founded [^.;]{0,60}? in ()(\d{4})[^.;]{0,80}?(?:has (?:served|been|led)|ever since|since then)"]
    for pat in pats:
        m = re.search(pat, text, re.I)
        if m:
            mon, yr = (m.group(1) or "").lower(), m.group(2)
            if yr and 1950 <= int(yr) <= dt.date.today().year:
                return f"{yr}-{MONTHS[mon]:02d}" if mon in MONTHS else yr
    return None


# ------------------------------------------------------------ one company
def gather(t: str, company: str, ua: str, op, crumb) -> dict:
    """Everything from the network for one company: officers, the CEO's name, biography texts. No AI yet."""
    offs = officers(op, crumb, t) if op else []
    ceo = pick_ceo(offs)
    name, bio, src_doc, first_txt, bio_txt = (ceo or {}).get("name"), "", None, None, None
    for txt, url, date, form in sec_docs(t, ua):
        if first_txt is None:
            first_txt = txt
        if not name:
            name = ceo_from_proxy(txt)
        if name:
            bio = bio_from_proxy(txt, clean_name(name))
            if bio:
                src_doc, bio_txt = (url, date, form), txt
                break
            if src_doc is None:
                src_doc = (url, date, form)
    if not name:
        return {"t": t, "none": 1, "fetched": dt.date.today().isoformat()}
    cn = clean_name(name)
    wk = wiki(cn, company)
    text = (bio + ("\n\nWikipedia: " + (wk.get("full") or wk["text"]) if wk else "")).strip()
    return {"t": t, "company": company, "name": cn, "ceo": ceo, "offs": offs, "bio": bio, "wk": wk, "text": text, "doc": src_doc,
            "team_src": team_src(offs, ceo, t, ua, [x for x in (bio_txt, first_txt) if x], (src_doc or (None, None, None))[2])}


def _person_re(name: str):
    """'Amy E. Hood' -> a pattern for 'Amy Hood' / 'Amy E. Hood' / 'Ms. Hood' at the start of a career sentence."""
    w = [x for x in re.split(r"\s+", clean_name(name)) if x]
    if len(w) < 2:
        return None
    first, last = re.escape(w[0]), re.escape(w[-1])
    return re.compile(r"(?:" + first + r"(?:\s+[A-Z][\w.]*){0,2}\s+" + last + r"|(?:Mr|Ms|Mrs|Dr)\.?\s+" + last + r")\b[^.]{0,90}?\b"
                      r"(?:has served|has been|serves|served|joined|was appointed|was named|was elected|became|is (?:our|the))\b")


def team_bio(texts: list, name: str, others: list) -> str:
    """The passage that starts with this executive's own career sentence (the "Executive Officers" part of a 10-K or
    proxy), cut where the next executive's starts. Empty when there is no such passage: better nothing than someone else's."""
    pr = _person_re(name)
    if not pr:
        return ""
    stops = [p for p in (_person_re(o) for o in others if o != name) if p]
    for txt in texts:
        for m in pr.finditer(txt):
            seg = txt[m.start(): m.start() + 1800]
            cut = len(seg)
            for sp in stops:
                k = sp.search(seg, 40)
                if k:
                    cut = min(cut, k.start())
            k = re.search(r" Age:? \d{2}\b| Director Since|\bItem \d+[A-Z]?\.", seg[40:])
            if k:
                cut = min(cut, 40 + k.start())
            seg = seg[:cut].strip()
            if len(seg) >= 120 and (CAREER.search(seg) or re.search(r"\b(?:19|20)\d{2}\b", seg)):   # it already opens with their own career sentence
                return seg[:1600]
    return ""


def team_src(offs: list, ceo, t: str, ua: str, texts: list, form) -> list[dict]:
    """The rest of the top team (up to 4, Yahoo's officer order) with the filing passage about each one. Executive
    biographies are usually in the 10-K ("Information about our Executive Officers"), so that's read too."""
    team = [o for o in offs if o is not ceo and o.get("name")][:4]
    if not team:
        return []
    if form != "10-K":
        try:
            for txt, _u, _d, _f in sec_docs(t, ua, ("10-K", "20-F", "40-F")):
                texts = texts + [txt]
                break
        except Exception:  # noqa: BLE001
            pass
    names = [clean_name(o["name"]) for o in offs if o.get("name")]
    return [{"name": clean_name(o["name"]), "title": o.get("title"), "age": o.get("age"), "bio": team_bio(texts, clean_name(o["name"]), names)} for o in team]


def finish(g: dict, facts: dict | None, ua: str, how: str) -> dict:
    """The stored record: facts (from AI or the pattern reader) plus stock records for listed earlier employers."""
    if g.get("none"):
        return g
    t, company, text, ceo, offs = g["t"], g["company"], g["text"], g["ceo"], g["offs"]
    if not facts:
        facts, how = (regex_extract(g["name"], company, text) if text else {}), "pattern"
    for p in facts.get("prior") or []:
        tk = listed_ticker(p["company"], ua)
        if tk and tk != t:
            p["t"] = tk
            p["perf"] = perf(tk, p.get("from"), p.get("to"))
    since = facts.get("ceo_since") or ceo_since_text(text, g["name"])
    here = perf(t, since, None) if since else None
    doc = g.get("doc") or (None, None, None)
    return {"t": t, "name": g["name"], "title": (ceo or {}).get("title") or "Chief Executive Officer",
            "age": (ceo or {}).get("age"), "born": (ceo or {}).get("yearBorn"), "pay": ((ceo or {}).get("totalPay") or {}).get("raw") if isinstance((ceo or {}).get("totalPay"), dict) else (ceo or {}).get("totalPay"),
            "since": since, "founder": bool(facts.get("founder")), "here": here, "prior": facts.get("prior") or [], "edu": facts.get("education") or [],
            "inside": facts.get("inside") or [], "boards": facts.get("boards") or [], "summary": facts.get("summary"), "bio": g["bio"][:1600],
            "wiki": ({"text": g["wk"]["text"], "url": g["wk"]["url"]} if g.get("wk") else None),
            "origin": facts.get("origin"), "highlights": facts.get("highlights") or [],
            "proxy": doc[0], "proxy_date": doc[1], "doc_form": doc[2], "how": how, "fetched": dt.date.today().isoformat(),
            "others": [[clean_name(o.get("name", "")), o.get("title"), o.get("age")] for o in offs if o is not ceo][:4],
            "team": team_rec(g.get("team_src") or [], facts.get("team") or [], ua, t)}


def team_rec(src: list, ai: list, ua: str, t: str) -> list[dict]:
    """Each top executive: title, age, and their career (AI-read from their own filing passage; else a pattern read)."""
    by = {norm(m.get("name") or ""): m for m in ai if isinstance(m, dict)}
    out = []
    for m in src:
        f = by.get(norm(m["name"]))
        if not f and m.get("bio"):
            rx = regex_extract(m["name"], "", m["bio"])
            f = {"prior": rx.get("prior") or [], "education": rx.get("education") or []}
        f = f or {}
        prior = []
        for p in (f.get("prior") or [])[:6]:
            p = {k: p.get(k) for k in ("company", "role", "from", "to")}
            tk = listed_ticker(p["company"], ua) if p.get("company") else None
            if tk and tk != t:
                p["t"] = tk
            prior.append(p)
        out.append({"name": m["name"], "title": m.get("title"), "age": m.get("age"), "joined": f.get("joined"),
                    "summary": f.get("summary"), "prior": prior, "edu": f.get("education") or [], "inside": f.get("inside") or [],
                    "bio": (m.get("bio") or "")[:700] if not f.get("summary") else ""})
    return out


def build_one(t: str, company: str, ua: str, op, crumb) -> dict:
    g = gather(t, company, ua, op, crumb)
    if g.get("none") or not g["text"]:
        return finish(g, None, ua, "pattern")
    facts = ai_extract_batch([g]).get(t)
    return finish(g, facts, ua, "ai2" if facts else "pattern")


def build_all(priority: list[tuple[str, str]], cfg: dict, max_new: int = 20, max_age_days: int = 30, budget_s: int = 420) -> int:
    """priority = [(ticker, company name), ...] most important first. Refreshes up to max_new tickers, then writes the
    app's data/ceo shards. Returns how many tickers have leadership data."""
    from .sec13f import _ua
    from .sources import _yahoo_session
    CACHE.mkdir(parents=True, exist_ok=True)
    ua = _ua(cfg)
    op, crumb = _yahoo_session()
    from .analysis import find_claude
    have_ai = bool(find_claude())
    done, now = 0, time.time()
    t_end = time.time() + budget_s                 # never hold up a Market Pulse update: the rest waits for the next run
    try:                                           # after the priority list: every other listed stock (upgrades basic records)
        si = json.loads((ROOT / "app" / "data" / "search-index.json").read_text(encoding="utf-8"))
        priority = list(priority) + [(r[0], r[1]) for r in si.get("stocks") or [] if r[2] != "ETF"]
    except Exception:  # noqa: BLE001
        pass
    # half of every run goes to companies that have never been researched (biggest first), so the whole list fills in
    # on the schedule instead of waiting behind upgrades of the ones that already have a basic record
    fund = re.compile(r"\b(ETF|Fund|Trust|ETN|Index|Acquisition Corp|SPAC|Notes?|Warrants?|Units?|Preferred|Depositary Shares? Series)\b", re.I)
    fresh = [(t, c) for t, c in priority if not fund.search(c or "") and not (CACHE / f"{t}.json").exists()]
    seen_p = set()
    priority = [x for x in fresh[:max(4, (max_new * 2) // 3)] + list(priority) if not (x[0] in seen_p or seen_p.add(x[0]))]
    gathered = []
    for t, company in priority:
        if len(gathered) + done >= max_new or time.time() > t_end:
            break
        f = CACHE / f"{t}.json"
        if f.exists() and now - f.stat().st_mtime < max_age_days * 86400:
            try:
                rec0 = json.loads(f.read_text(encoding="utf-8"))
                # weak = still basic; but one the AI already tried (and couldn't read) waits 14 days, so it can't block the queue
                weak = (rec0.get("how") in ("pattern", "ai") or (rec0.get("how") == "ai2" and "team" not in rec0)) and have_ai and now - (rec0.get("ai_try") or 0) > 14 * 86400
            except ValueError:
                weak = True
            if not weak:
                continue
        try:
            g = gather(t, company, ua, op, crumb)
        except Exception as e:  # noqa: BLE001
            log(f"leaders: {t} failed: {e}"); continue
        if g.get("none") or not g.get("text"):
            rec = finish(g, None, ua, "pattern")
            rec["ai_try"] = time.time()                # nothing for the AI to read: look again in 14 days, not every run
            f.write_text(json.dumps(rec), encoding="utf-8"); done += 1
        else:
            gathered.append(g)
    bsz = max(6, min(9, max_new))                  # several biographies per Claude call: light on the usage limit
    for i in range(0, len(gathered), bsz):
        part = gathered[i:i + bsz]
        facts, answered = ai_extract_batch2(part) if have_ai else ({}, False)   # answered = Claude replied (not a usage-limit / network failure)
        for g in part:
            try:
                rec = finish(g, facts.get(g["t"]), ua, "ai2" if facts.get(g["t"]) else "pattern")
                if answered and not facts.get(g["t"]):
                    rec["ai_try"] = time.time()    # the AI read it and found nothing usable: retry in 14 days, not every run
                (CACHE / f"{g['t']}.json").write_text(json.dumps(rec), encoding="utf-8")
                done += 1
            except Exception as e:  # noqa: BLE001
                log(f"leaders: {g['t']} failed: {e}")
    try:
        fill_since(cfg, budget_s=60)                # "CEO since" for records the biography doesn't date
    except Exception as e:  # noqa: BLE001
        log(f"leaders: CEO dates failed: {e}")
    n = write_shards()
    log(f"leaders: {done} refreshed, {n} companies with leadership data, {max(0, len(fresh) - done)} not researched yet")
    return n


def write_shards() -> int:
    try:
        extra = json.loads((CACHE / "_since.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        extra = {}
    shards = [dict() for _ in range(SHARDS)]
    n = 0
    for f in CACHE.glob("*.json"):
        if f.stem.startswith("_"):
            continue
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if rec.get("none"):
            continue
        if not rec.get("since"):                   # older records: read the date from the stored biography text
            rec["since"] = ceo_since_text((rec.get("bio") or "") + " " + ((rec.get("wiki") or {}).get("text") or ""), rec.get("name") or "")
        if not rec.get("since") and (extra.get(f.stem) or [None])[0]:   # else Wikidata / the SEC 8-K (fill_since)
            rec["since"], rec["since_src"] = extra[f.stem][0], extra[f.stem][1]
        shards[shard_of("c:" + f.stem)]["c:" + f.stem] = rec
        n += 1
    OUT.mkdir(parents=True, exist_ok=True)
    for i, sh in enumerate(shards):
        (OUT / f"{i}.json").write_text(json.dumps(sh, separators=(",", ":")), encoding="utf-8")
    return n


def backfill(cfg: dict, gather_threads: int = 6, ai_parallel: int = 1, batch: int = 6, limit: int | None = None) -> None:
    """Research every listed stock (biggest first) that has no v2 record yet. Network work runs in parallel threads,
    Claude reads several biographies per call; shards are rewritten every ~100 companies so the app fills in as it goes."""
    from concurrent.futures import ThreadPoolExecutor
    from .sec13f import _ua
    from .sources import _yahoo_session
    CACHE.mkdir(parents=True, exist_ok=True)
    ua = _ua(cfg)
    op, crumb = _yahoo_session()
    si = json.loads((ROOT / "app" / "data" / "search-index.json").read_text(encoding="utf-8"))
    inv = {}
    try:
        inv = {r["t"]: r for r in json.loads((ROOT / "app" / "data" / "invest.json").read_text(encoding="utf-8")).get("stocks", []) if isinstance(r, dict) and r.get("t")}
    except Exception:  # noqa: BLE001
        pass
    todo = []
    for row in si.get("stocks") or []:
        t, nm, kind = row[0], row[1], row[2]
        if kind == "ETF" or re.search(r"\b(ETF|Fund|Trust|ETN|Index|Acquisition Corp|SPAC|Notes?|Warrants?|Units?|Preferred|Depositary Shares? Series)\b", nm or "", re.I):
            continue
        f = CACHE / f"{t}.json"
        if f.exists():
            try:
                r = json.loads(f.read_text(encoding="utf-8"))
                if r.get("how") == "ai2" or (r.get("none") and time.time() - f.stat().st_mtime < 30 * 86400):
                    continue
                if os.environ.get("MP_LEADERS_NO_AI"):        # no-AI pass: only companies never researched
                    continue
            except ValueError:
                pass
        todo.append((t, nm, (inv.get(t) or {}).get("mcap") or 0))
    todo.sort(key=lambda x: -x[2])
    if limit:
        todo = todo[:limit]
    log(f"leaders backfill: {len(todo)} companies to research")
    lock, pending, stats = threading.Lock(), [], {"done": 0, "none": 0, "ai": 0, "pattern": 0, "since_write": 0}
    ai_pool = ThreadPoolExecutor(max_workers=ai_parallel)

    def save(rec):
        (CACHE / f"{rec['t']}.json").write_text(json.dumps(rec), encoding="utf-8")
        with lock:
            stats["done"] += 1
            stats["since_write"] += 1
            stats["none" if rec.get("none") else ("ai" if rec.get("how") == "ai2" else "pattern")] += 1
            if stats["since_write"] >= 100:
                stats["since_write"] = 0
                n = write_shards()
                log(f"leaders backfill: {stats['done']}/{len(todo)} done ({stats['ai']} ai, {stats['pattern']} pattern, {stats['none']} no CEO); {n} in the app")

    def run_batch(gs):
        try:
            facts = ai_extract_batch(gs)
        except Exception as e:  # noqa: BLE001
            log(f"leaders backfill: AI batch failed: {e}"); facts = {}
        for g in gs:
            try:
                save(finish(g, facts.get(g["t"]), ua, "ai2" if facts.get(g["t"]) else "pattern"))
            except Exception as e:  # noqa: BLE001
                log(f"leaders backfill: {g['t']} failed: {e}")

    def one(item):
        t, nm, _ = item
        try:
            g = gather(t, nm, ua, op, crumb)
        except Exception as e:  # noqa: BLE001
            log(f"leaders backfill: {t} gather failed: {e}"); return
        if g.get("none") or not g.get("text"):
            save(finish(g, None, ua, "pattern")); return
        with lock:
            pending.append(g)
            ready = pending[:batch] if len(pending) >= batch else None
            if ready:
                del pending[:batch]
        if ready:
            ai_pool.submit(run_batch, ready)

    with ThreadPoolExecutor(max_workers=gather_threads) as ex:
        list(ex.map(one, todo))
    if pending:
        ai_pool.submit(run_batch, list(pending))
    ai_pool.shutdown(wait=True)
    n = write_shards()
    log(f"leaders backfill: finished {stats['done']} ({stats['ai']} ai, {stats['pattern']} pattern, {stats['none']} no CEO); {n} companies in the app")


if __name__ == "__main__":          # python -m pulse.leaders NVDA "NVIDIA" ...  (one-off test)
    import sys
    from . import ROOT as _R
    cfg = json.loads((_R / "config.json").read_text(encoding="utf-8"))
    loc = _R / "config.local.json"
    if loc.exists():
        cfg.update(json.loads(loc.read_text(encoding="utf-8")))
    a = sys.argv[1:]
    if a and a[0] == "--backfill":
        backfill(cfg, limit=int(a[1]) if len(a) > 1 else None)
        raise SystemExit(0)
    from .sec13f import _ua
    from .sources import _yahoo_session
    CACHE.mkdir(parents=True, exist_ok=True)
    op, crumb = _yahoo_session()
    for i in range(0, len(a), 2):
        r = build_one(a[i], a[i + 1], _ua(cfg), op, crumb)
        (CACHE / f"{a[i]}.json").write_text(json.dumps(r), encoding="utf-8")
        print(json.dumps({k: v for k, v in r.items() if k not in ("bio",)}, indent=1)[:2500])


# ------------------------------------------------------------ "CEO since" for every company (2026-11-29)
SINCE_CACHE = CACHE / "_since.json"
WD_QUERY = """SELECT ?ticker ?ceoLabel ?start WHERE { ?co p:P414 ?ex . ?ex pq:P249 ?ticker . ?co p:P169 ?st . ?st ps:P169 ?ceo .
  OPTIONAL { ?st pq:P580 ?start } FILTER NOT EXISTS { ?st pq:P582 ?end } SERVICE wikibase:label { bd:serviceParam wikibase:language "en". } }"""


def _surname(n: str) -> str:
    w = [x for x in re.split(r"[\s,.]+", clean_name(n or "")) if len(x) > 1]
    return norm(w[-1]) if w else ""


def wikidata_since() -> dict:
    """{ticker: (CEO name, 'YYYY' or 'YYYY-MM')} from Wikidata's company records (one query, cached a week)."""
    f = CACHE / "_wikidata_ceo.json"
    if f.exists() and time.time() - f.stat().st_mtime < 7 * 86400:
        return json.loads(f.read_text(encoding="utf-8"))
    out = {}
    try:
        j = json.loads(http_get("https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(WD_QUERY), timeout=90, tries=2, ua=WIKI_UA))
        for b in j["results"]["bindings"]:
            st = (b.get("start") or {}).get("value", "")
            if not st:
                continue
            y, m, d = st[:4], st[5:7], st[8:10]
            out[b["ticker"]["value"].upper()] = [b["ceoLabel"]["value"], y if (m, d) == ("01", "01") else f"{y}-{m}"]
        f.write_text(json.dumps(out), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log(f"leaders: wikidata CEO dates unavailable: {e}")
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
    return out


EFFECTIVE = re.compile(r"effective (?:as of )?(" + "|".join(m.capitalize() for m in MONTHS) + r") (?:\d{1,2}, )?(\d{4})")


def sec_8k_since(name: str, ua: str, ticker: str = "") -> str | None:
    """The 8-K (Item 5.02) that named this person CEO: tries the full name, then first + last name only."""
    cn = clean_name(name)
    w = cn.split()
    for variant in ([cn] + ([f"{w[0]} {w[-1]}"] if len(w) > 2 else [])):
        r = _sec_8k_since(variant, ua, _cik(ticker, ua) if ticker else None)
        if r:
            return r
    return None


def _sec_8k_since(cn: str, ua: str, cik=None) -> str | None:
    sur = cn.split(" ")[-1] if cn else ""
    if not sur:
        return None
    q = urllib.parse.quote(f'"{cn}" "Chief Executive Officer"')
    try:
        j = json.loads(_sec(f"https://efts.sec.gov/LATEST/search-index?q={q}&forms=8-K", ua))
    except Exception:  # noqa: BLE001
        return None
    # the search result carries the document id: fetch each candidate filing and read the appointment sentence
    for h in sorted(j.get("hits", {}).get("hits", []), key=lambda h: h["_source"].get("file_date") or ""):
        s = h["_source"]
        if "5.02" not in (s.get("items") or []) or not s.get("ciks"):
            continue
        if cik and int(cik) not in [int(c) for c in s["ciks"]]:      # only the company's own filings
            continue
        adsh, _, docname = h["_id"].partition(":")
        url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (int(s["ciks"][0]), adsh.replace("-", ""), docname)
        try:
            raw = _sec(url, ua).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            continue
        txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)))
        for sent in re.split(r"(?<=[.;])\s+", txt):
            if sur in sent and re.search(r"(appoint|nam|elect|promot|succeed|become|serve)\w*[^.]{0,120}(Chief Executive Officer|CEO)", sent) \
                    and not re.search(r"(resign|retire|step(?:ped)? down|depart|terminat)\w*[^.]{0,60}" + re.escape(sur), sent):
                m = EFFECTIVE.search(sent)
                if m:
                    return f"{m.group(2)}-{MONTHS[m.group(1).lower()]:02d}"
                return (s.get("file_date") or "")[:7] or None
    return None


def fill_since(cfg: dict, budget_s: int = 90) -> int:
    """Gives every researched company a 'CEO since' date: the biography, else Wikidata (same CEO name), else the SEC
    8-K that announced the appointment. Results kept in _since.json; returns how many were filled this run."""
    from .sec13f import _ua
    ua = _ua(cfg)
    have = json.loads(SINCE_CACHE.read_text(encoding="utf-8")) if SINCE_CACHE.exists() else {}
    wd = wikidata_since()
    end, n = time.time() + budget_s, 0
    for f in CACHE.glob("*.json"):
        if f.stem.startswith("_") or time.time() > end:
            continue
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if rec.get("none") or rec.get("since") or (f.stem in have and (have[f.stem][0] or have[f.stem][1] == "not found v2")):
            continue
        if ceo_since_text((rec.get("bio") or "") + " " + ((rec.get("wiki") or {}).get("text") or "")):
            continue                                    # write_shards reads it from the text
        w = wd.get(f.stem)
        if w and _surname(w[0]) and _surname(w[0]) == _surname(rec.get("name")):
            have[f.stem] = [w[1], "Wikidata"]; n += 1
            continue
        s = sec_8k_since(rec.get("name") or "", ua, f.stem)
        have[f.stem] = [s, "SEC 8-K"] if s else [None, "not found v2"]
        n += bool(s)
    SINCE_CACHE.write_text(json.dumps(have), encoding="utf-8")
    return n
