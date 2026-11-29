"""Market Pulse package: sources (news, SEC, prices, outlook), archive (SQLite), analysis (Claude), rendering."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
DATA = ROOT / "data"
LOGS = ROOT / "logs"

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
