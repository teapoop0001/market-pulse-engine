import datetime as dt
import html
import re
import time
import urllib.error
import urllib.request

from . import LOGS

UA_BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MarketPulse/2.0"
UA_SEC = "MarketPulse personal research tool"


def log(msg: str) -> None:
    LOGS.mkdir(exist_ok=True)
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    try:
        print(line, flush=True)
    except Exception:  # noqa: BLE001  (pythonw has no console)
        pass
    with open(LOGS / "market_pulse.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def http_get(url: str, timeout: int = 20, tries: int = 3, ua: str = UA_BROWSER, opener=None) -> bytes:
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with (opener.open(req, timeout=timeout) if opener else urllib.request.urlopen(req, timeout=timeout)) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or i == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == tries - 1:
                raise
        time.sleep(5 * 2 ** i)
    raise RuntimeError("unreachable")


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(d: dt.datetime | None) -> str | None:
    if d is None:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def strip_html(s: str, limit: int = 400) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = html.unescape(re.sub(r"\s+", " ", s)).strip()
    return s[:limit]


def pct(v, digits=2) -> str:
    return "—" if v is None else f"{v * 100:+.{digits}f}%"


def fmt_price(v) -> str:
    if v is None:
        return "—"
    return f"{v:,.2f}" if abs(v) >= 1 else f"{v:.4f}"


def fmt_big(v) -> str:
    if v is None:
        return "—"
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if abs(v) >= div:
            return f"{v / div:,.2f}{suf}"
    return f"{v:,.0f}"


def curl_get(url: str, timeout: int = 40, ua: str = UA_BROWSER) -> bytes:
    """For sites that stall on Python's own HTTP client but serve curl (FRED, Nasdaq): curl ships with Windows 10+ and Linux."""
    import shutil
    import subprocess
    curl = shutil.which("curl") or r"C:\Windows\System32\curl.exe"
    r = subprocess.run([curl, "-s", "-L", "--fail", "--max-time", str(timeout), "-A", ua, url], capture_output=True, timeout=timeout + 10)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(f"curl failed ({r.returncode}) for {url[:80]}")
    return r.stdout
