"""Market Pulse package: sources (news, SEC, prices, outlook), archive (SQLite), analysis (Claude), rendering."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
DATA = ROOT / "data"
LOGS = ROOT / "logs"

# The SQLite databases live OUTSIDE the Google Drive folder on the PC: Drive syncing a database file mid-write corrupted
# pulse.db on 2026-12-04 (it left a "pulse (1).db-journal" behind). The cloud runner (GitHub Actions) keeps data/.
# A clean daily snapshot still goes to data/db-backup/ (db.backup_daily), so Drive has a copy that is never mid-write.
import os as _os0
DBDIR = Path(_os0.environ.get("MP_DB_DIR") or (Path(_os0.environ["LOCALAPPDATA"]) / "MarketPulse" / "db"
                                               if _os0.name == "nt" and _os0.environ.get("LOCALAPPDATA") and not _os0.environ.get("GITHUB_ACTIONS")
                                               else DATA))

# Windows: programs the app starts (curl, git, Edge, claude) must never flash a console window on the desktop,
# especially during the scheduled background runs.
import os as _os
import subprocess as _sp

if _os.name == "nt" and not getattr(_sp.Popen, "_mp_nowindow", False):
    _orig_init = _sp.Popen.__init__

    def _quiet_init(self, *a, **kw):
        kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000      # CREATE_NO_WINDOW
        _orig_init(self, *a, **kw)

    _sp.Popen.__init__ = _quiet_init
    _sp.Popen._mp_nowindow = True
