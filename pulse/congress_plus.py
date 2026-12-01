"""Politicians, deeper (2026-11-29): a profile for every member of Congress who trades, how their trades did, whether
they filed on time, and trades in industries their own committees oversee.

Sources (precise digging, all public, no login):
  - unitedstates/congress-legislators (github.com/unitedstates/congress-legislators, maintained, public domain):
    legislators-current / committees-current / committee-membership-current - who each member is (party, state,
    district, first elected, birthday, leadership role, website) and every committee and subcommittee seat with the
    member's title (Chair, Ranking Member...). Keyed by the same Bioguide IDs Capitol Trades uses.
  - Member photos: unitedstates.github.io/images/congress/225x275/<bioguide>.jpg (public domain, official portraits).
  - Capitol Trades (already in pulse/congress.py): every trade, the committees the member sat on WHEN they traded,
    the price on the trade date and the days it took to report it.
  - SEC EDGAR submissions (data.sec.gov): each company's official industry code (SIC), used to see which industry a
    traded stock is in. Kept in app/data/pol/sic.json so the cloud copy can reuse it.
  - Market Pulse's own monthly price history (app/data/p, pulse/history.py): the stock and SPY since each trade.

Rules shown in the app:
  - The STOCK Act requires a trade to be reported within 45 days of the member learning of it; reported later = "late".
  - "Committee overlap" = the member sat on a committee whose jurisdiction covers the company's industry at the time of
    the trade (e.g. Armed Services + a defense contractor). It is context, not proof of wrongdoing.
  - "vs S&P 500" = the stock from the trade price (or that month's close) to the latest close, next to SPY over the
    same months. Options and crypto trades aren't scored.
"""
import datetime as dt
import json
import os
import re
import threading
import time
from pathlib import Path

from . import DATA, ROOT
from .util import http_get, log

CACHE = DATA / "congress"
OUT = ROOT / "app" / "data" / "pol"
UA = "MarketPulse/2.0 (personal research)"
RAW = "https://raw.githubusercontent.com/unitedstates/congress-legislators/main/"
PAGES = "https://unitedstates.github.io/congress-legislators/"

# committee (Capitol Trades / THOMAS code) -> industries it oversees
COMMITTEE_FIELDS = {
    "hsas": ["defense"], "ssas": ["defense"], "hlig": ["defense", "tech"], "slin": ["defense", "tech"],
    "hshm": ["defense", "tech"], "ssga": ["defense", "tech"],
    "hsba": ["finance"], "ssbk": ["finance"],
    "hsif": ["health", "energy", "telecom"], "sshr": ["health"], "hswm": ["health"], "ssfi": ["health"],
    "hsag": ["agriculture"], "ssaf": ["agriculture"],
    "sseg": ["energy", "mining"], "hsii": ["energy", "mining"],
    "ssev": ["transport", "construction", "energy"], "hspw": ["transport", "construction"],
    "sscm": ["telecom", "tech", "transport"], "hssy": ["tech", "defense"],
}
FIELD_NAME = {"defense": "defense", "tech": "technology", "finance": "banking & finance", "health": "health care", "energy": "energy",
              "telecom": "telecom & media", "agriculture": "agriculture & food", "mining": "mining & natural resources",
              "transport": "transportation", "construction": "construction & infrastructure"}


def sic_field(sic: int) -> str | None:
    """SEC industry code -> the field a committee would oversee."""
    s = int(sic or 0)
    if 3720 <= s <= 3729 or 3760 <= s <= 3769 or 3480 <= s <= 3489 or s in (3812, 3795, 3730, 3731):
        return "defense"
    if 6000 <= s <= 6799:
        return "finance"
    if 2830 <= s <= 2836 or 3841 <= s <= 3851 or 8000 <= s <= 8099 or s in (5122, 5912, 8731):
        return "health"
    if 1300 <= s <= 1399 or s == 2911 or 4610 <= s <= 4619 or 4900 <= s <= 4991 or 1200 <= s <= 1299:
        return "energy"
    if 100 <= s <= 999 or 2000 <= s <= 2099 or 2870 <= s <= 2879 or s == 3523:
        return "agriculture"
    if 4800 <= s <= 4899 or 3660 <= s <= 3669 or 2710 <= s <= 2741 or 7810 <= s <= 7819:
        return "telecom"
    if 3570 <= s <= 3579 or 3670 <= s <= 3679 or 7370 <= s <= 7379 or 3820 <= s <= 3829:
        return "tech"
    if 4000 <= s <= 4799 or 3710 <= s <= 3716 or 3740 <= s <= 3743:
        return "transport"
    if 1500 <= s <= 1799 or 3240 <= s <= 3299 or 3530 <= s <= 3533:
        return "construction"
    if 1000 <= s <= 1099 or 1400 <= s <= 1499 or 3330 <= s <= 3339:
        return "mining"
    return None


# ------------------------------------------------------------ people + committees
def _cached(name: str, url_raw: str, url_json: str, days: int = 3):
    f = CACHE / f"_{name}.json"
    if f.exists() and time.time() - f.stat().st_mtime < days * 86400:
        return json.loads(f.read_text(encoding="utf-8"))
    data = None
    try:
        import yaml                                       # the repo's YAML is updated first
        data = yaml.safe_load(http_get(url_raw, timeout=60, ua=UA).decode("utf-8"))
    except Exception:  # noqa: BLE001
        try:
            data = json.loads(http_get(url_json, timeout=60, ua=UA))
        except Exception as e:  # noqa: BLE001
            log(f"congress+: {name} unavailable: {e}")
    if data is not None:
        CACHE.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data, default=str), encoding="utf-8")
        return data
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def people() -> tuple[dict, dict]:
    """({bioguide: profile}, {committee code: name})"""
    leg = _cached("legislators", RAW + "legislators-current.yaml", PAGES + "legislators-current.json") or []
    com = _cached("committees", RAW + "committees-current.yaml", PAGES + "committees-current.json") or []
    mem = _cached("membership", RAW + "committee-membership-current.yaml", PAGES + "committee-membership-current.json") or {}
    names, parent = {}, {}
    for c in com:
        code = (c.get("thomas_id") or "").lower()
        if not code:
            continue
        ch = {"house": "House", "senate": "Senate", "joint": "Joint"}.get(c.get("type"), "")
        names[code] = c.get("name") or code
        for sc in c.get("subcommittees") or []:
            names[code + str(sc.get("thomas_id"))] = sc.get("name") or ""
            parent[code + str(sc.get("thomas_id"))] = code
        if ch and not names[code].startswith(ch):
            names[code] = f"{ch} {names[code]}"
    seats: dict = {}
    for code, lst in (mem or {}).items():
        code = code.lower()
        for m in lst or []:
            b = m.get("bioguide")
            if not b:
                continue
            seats.setdefault(b, []).append((code, m.get("title") or "", m.get("rank") or 99))
    out = {}
    today = dt.date.today()
    for p in leg:
        b = (p.get("id") or {}).get("bioguide")
        terms = p.get("terms") or []
        if not b or not terms:
            continue
        last = terms[-1]
        bday = str((p.get("bio") or {}).get("birthday") or "")
        age = None
        if re.match(r"\d{4}-\d{2}-\d{2}", bday):
            y, mo, d = map(int, bday[:10].split("-"))
            age = today.year - y - ((today.month, today.day) < (mo, d))
        first = {}
        for t in terms:
            first.setdefault(t.get("type"), str(t.get("start"))[:4])
        lead = [r.get("title") for r in (p.get("leadership_roles") or []) if not r.get("end") or str(r.get("end")) >= today.isoformat()]
        comms = {}
        for code, title, rank in sorted(seats.get(b, []), key=lambda x: x[2]):
            top = parent.get(code, code)
            e = comms.setdefault(top, {"n": names.get(top, top.upper()), "role": "", "sub": []})
            if code == top:
                e["role"] = title
            else:
                e["sub"].append(names.get(code, code) + (f" ({title})" if title else ""))
        nm = p.get("name") or {}
        out[b] = {"name": nm.get("official_full") or f"{nm.get('first', '')} {nm.get('last', '')}".strip(),
                  "party": (last.get("party") or "")[:1], "state": last.get("state"), "district": last.get("district"),
                  "chamber": "S" if last.get("type") == "sen" else "H", "since": first.get(last.get("type")),
                  "house_since": first.get("rep"), "senate_since": first.get("sen"), "term_end": str(last.get("end"))[:10],
                  "age": age, "lead": lead[:2], "url": last.get("url"), "committees": list(comms.values())}
    return out, names


# ------------------------------------------------------------ industry codes (SEC)
SIC_LOCK = threading.Lock()


def sic_map(tickers: list[str], budget_s: int = 120) -> dict:
    """{ticker: [sic, description]} for the traded tickers, filling the gaps for up to budget_s seconds a run."""
    f = OUT / "sic.json"
    have = {}
    for src in (f, _site_path("data/pol/sic.json")):
        if src and src.exists():
            try:
                have = {**json.loads(src.read_text(encoding="utf-8")), **have}
            except ValueError:
                pass
    missing = [t for t in tickers if t not in have and re.fullmatch(r"[A-Z][A-Z.\-]{0,6}", t)]
    if missing:
        try:
            from market_pulse import load_cfg
            from .sec13f import _ua
            ua = _ua(load_cfg())
        except Exception:  # noqa: BLE001  (cloud: no contact e-mail, keep what's published)
            ua = None
        if ua:
            from .leaders import _tickers
            ciks = {v["ticker"]: v["cik_str"] for v in _tickers(ua).values()}
            end = time.time() + budget_s
            for t in missing:
                if time.time() > end:
                    break
                cik = ciks.get(t) or ciks.get(t.replace(".", "-"))
                if not cik:
                    have[t] = [0, ""]
                    continue
                try:
                    time.sleep(0.35)                       # gentle: the leadership backfill also reads the SEC
                    j = json.loads(http_get("https://data.sec.gov/submissions/CIK%010d.json" % cik, timeout=40, ua=ua))
                    have[t] = [int(j.get("sic") or 0), j.get("sicDescription") or ""]
                except Exception:  # noqa: BLE001
                    continue
    OUT.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(have, separators=(",", ":")), encoding="utf-8")
    return have


# ------------------------------------------------------------ prices
def _site_path(rel: str) -> Path | None:
    s = os.environ.get("MP_SITE_DIR")
    return Path(s) / rel if s else None


def price_series() -> dict:
    """{ticker: (start yyyy-mm, [monthly closes])} from the app's 5-year history shards (or the published copy)."""
    base = ROOT / "app" / "data" / "p"
    if not base.exists() or not any(base.glob("*.json")):
        sp = _site_path("data/p")
        base = sp if sp and sp.exists() else base
    out = {}
    for f in base.glob("*.json"):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        for k, v in j.items():
            if k.startswith("p:s:") and isinstance(v, dict) and v.get("m") and v.get("s"):
                out[k[4:]] = (v["s"], v["m"])
    return out


def _idx(start: str, ym: str) -> int:
    y0, m0 = map(int, start.split("-"))
    y1, m1 = map(int, ym.split("-"))
    return (y1 - y0) * 12 + (m1 - m0)


class Scorer:
    def __init__(self, prices: dict, sic: dict, names: dict):
        self.p, self.sic, self.names = prices, sic, names
        self.spy = prices.get("SPY")

    def perf(self, r) -> tuple[float | None, float | None]:
        """(stock % since the trade, SPY % over the same months) or (None, None)."""
        t, day, price = r[3], r[1] or "", r[13]
        if not self.spy or t not in self.p or len(day) < 7 or (len(r) > 18 and r[18] == "stock-options") or t.startswith("$"):
            return None, None
        s0, m = self.p[t]
        i = _idx(s0, day[:7])
        if i < 0 or i >= len(m) - 1:
            return None, None
        entry = m[i]
        if price and entry and 0.6 < price / entry < 1.6:      # the reported trade price when it is plausible
            entry = price
        j = _idx(self.spy[0], day[:7])
        if j < 0 or j >= len(self.spy[1]) - 1 or not entry:
            return None, None
        return round((m[-1] / entry - 1) * 100, 1), round((self.spy[1][-1] / self.spy[1][j] - 1) * 100, 1)

    def overlap(self, r) -> str:
        sic = (self.sic.get(r[3]) or [0])[0]
        field = sic_field(sic) if sic else None
        if not field:
            return ""
        hits = [c for c in (r[16] or []) if field in COMMITTEE_FIELDS.get(c, [])]
        if not hits:
            return ""
        nm = self.names.get(hits[0], hits[0].upper())
        return f"{nm} (oversees {FIELD_NAME[field]})"

    def extras(self, r) -> list:
        a, b = self.perf(r)
        return [a, b, self.overlap(r)]


def build(rows: list, slim, scorer: "Scorer", profiles: dict, today: dt.date) -> None:
    """app/data/pol/members.json (everyone who trades, with their record) and app/data/pol/m/<bioguide>.json."""
    d365 = (today - dt.timedelta(days=365)).isoformat()
    d3y = (today - dt.timedelta(days=3 * 365)).isoformat()
    by: dict = {}
    for r in rows:
        if r[4] in ("buy", "sell") and r[17]:
            by.setdefault(r[17], []).append(r)
    (OUT / "m").mkdir(parents=True, exist_ok=True)
    listing = []
    for pid, rs in by.items():
        rs.sort(key=lambda r: (r[1] or "", r[2] or ""), reverse=True)
        last = rs[0]
        prof = profiles.get(pid) or {}
        scored, overl, late, gaps = [], 0, 0, []
        trades = []
        for r in rs:
            ex = scorer.extras(r)
            g = r[15]
            if isinstance(g, (int, float)):
                gaps.append(g)
                late += g > 45
            if ex[2]:
                overl += 1
            if r[4] == "buy" and ex[0] is not None and (r[1] or "") >= d3y:
                scored.append((ex[0], ex[1], r))
            trades.append([r[3][1:] if r[3].startswith("$") else r[3], r[12] or ""] + slim(r) + ex)
        perf = None
        if scored:
            exs = [a - b for a, b, _ in scored]
            perf = {"n": len(scored), "avg": round(sum(a for a, _, _ in scored) / len(scored), 1),
                    "avg_ex": round(sum(exs) / len(exs), 1), "win": round(100 * sum(1 for e in exs if e > 0) / len(exs))}
        uniq, seen = [], set()                         # one entry per stock and day (a trade split across accounts)
        for x in scored:
            k = (x[2][3], x[2][1])
            if k not in seen:
                seen.add(k); uniq.append(x)
        best = sorted(uniq, key=lambda x: -(x[0] - x[1]))[:3]
        worst = sorted(uniq, key=lambda x: (x[0] - x[1]))[:3]
        y = [r for r in rs if (r[1] or "") >= d365]
        tick: dict = {}
        for r in y:
            k = r[3][1:] if r[3].startswith("$") else r[3]
            if not k.startswith("#"):                  # bonds/funds without a ticker aren't "top tickers"
                tick[k] = tick.get(k, 0) + 1
        rec = {"id": pid, "n": prof.get("name") or last[8], "p": prof.get("party") or last[9], "s": prof.get("state") or last[10],
               "c": prof.get("chamber") or (last[7] or "")[:1].upper(), "d": prof.get("district"), "cur": bool(prof),
               "since": prof.get("since"), "age": prof.get("age"), "lead": prof.get("lead") or [],
               "b": sum(1 for r in rs if r[4] == "buy"), "x": sum(1 for r in rs if r[4] == "sell"),
               "b1": sum(1 for r in y if r[4] == "buy"), "x1": sum(1 for r in y if r[4] == "sell"), "v1": sum(r[5] or 0 for r in y),
               "first": rs[-1][1], "last": last[2], "late": late, "late_pct": round(100 * late / len(gaps)) if gaps else None,
               "gap": round(sorted(gaps)[len(gaps) // 2]) if gaps else None, "over": overl, "perf": perf,
               "top": [k for k, _ in sorted(tick.items(), key=lambda kv: -kv[1])[:5]],
               "nt": sum(1 for r in rs if r[3].startswith("#"))}           # trades in bonds/funds without a ticker
        listing.append(rec)
        full = dict(rec, committees=prof.get("committees") or [], url=prof.get("url"), term_end=prof.get("term_end"),
                    house_since=prof.get("house_since"), senate_since=prof.get("senate_since"),
                    best=[[r[3], r[12] or "", r[1], a, b] for a, b, r in best], worst=[[r[3], r[12] or "", r[1], a, b] for a, b, r in worst],
                    trades=trades[:300], total=len(trades), fetched=today.isoformat())
        (OUT / "m" / f"{pid}.json").write_text(json.dumps(full, separators=(",", ":")), encoding="utf-8")
    listing.sort(key=lambda m: (-(m["b1"] + m["x1"]), -(m["b"] + m["x"])))
    # everyone else serving now (no trades reported in the record), so any member can be searched
    others = []
    for pid, prof in profiles.items():
        if pid in by:
            continue
        rec = {"id": pid, "n": prof.get("name") or pid, "p": prof.get("party"), "s": prof.get("state"), "c": prof.get("chamber"),
               "d": prof.get("district"), "cur": True, "since": prof.get("since"), "age": prof.get("age"), "lead": prof.get("lead") or [],
               "b": 0, "x": 0, "b1": 0, "x1": 0, "v1": 0, "first": None, "last": None, "late": 0, "late_pct": None, "gap": None,
               "over": 0, "perf": None, "top": [], "nt": 0}
        others.append([pid, rec["n"], rec["p"], rec["s"], rec["c"], rec["d"]])
        full = dict(rec, committees=prof.get("committees") or [], url=prof.get("url"), term_end=prof.get("term_end"),
                    house_since=prof.get("house_since"), senate_since=prof.get("senate_since"), best=[], worst=[], trades=[], total=0,
                    fetched=today.isoformat())
        (OUT / "m" / f"{pid}.json").write_text(json.dumps(full, separators=(",", ":")), encoding="utf-8")
    others.sort(key=lambda o: o[1])
    since = min((r[1] for r in rows if r[1]), default="")
    (OUT / "members.json").write_text(json.dumps({"members": listing, "others": others, "since": since, "fetched": today.isoformat()},
                                                 separators=(",", ":")), encoding="utf-8")
    log(f"congress+: {len(listing)} member profiles ({sum(1 for m in listing if m['cur'])} serving now) + {len(others)} serving members with no trades, "
        f"{sum(1 for m in listing if m['perf'])} with scored buys")


def make_scorer(rows: list) -> tuple["Scorer", dict]:
    tick = sorted({r[3] for r in rows if r[4] in ("buy", "sell") and not r[3].startswith("$") and (r[1] or "") >= "2022-01-01"})
    try:
        profiles, names = people()
    except Exception as e:  # noqa: BLE001
        log(f"congress+: member records failed: {e}"); profiles, names = {}, {}
    sic = sic_map(tick)
    return Scorer(price_series(), sic, names), profiles
