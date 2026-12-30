"""Local karaoke converter."""

import os
from pathlib import Path
import sys

APP_NAME = "Kara-YO-ke"
UI_FONT = "Helvetica Neue" if sys.platform == "darwin" else "Segoe UI"

# The Windows PySide6 wheel contains the MSVC runtime used by PyTorch too.
# Make it available to the separate conversion process on a clean Windows PC.
if os.name == "nt":
    _qt = Path(sys.prefix) / "Lib/site-packages/PySide6"
    if _qt.is_dir():
        _dlls = os.add_dll_directory(str(_qt))
