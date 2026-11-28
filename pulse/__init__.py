"""Market Pulse package: sources (news, SEC, prices, outlook), archive (SQLite), analysis (Claude), rendering."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
DATA = ROOT / "data"
LOGS = ROOT / "logs"
