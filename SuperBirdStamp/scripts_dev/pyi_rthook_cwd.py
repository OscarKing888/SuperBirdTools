"""PyInstaller runtime hook: set working directory to the bundled resource directory.

This ensures that relative paths like ``config/templates/default.json``
resolve correctly when the app is launched from a desktop shortcut or macOS
Finder (where the default CWD is often / or the user home).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def _configure_windows_exiftool() -> None:
    """Point external metadata jobs at the installed ExifTool tree."""
    if not sys.platform.startswith("win"):
        return
    if any(os.environ.get(name, "").strip() for name in ("EXIFTOOL_EXE", "EXIFTOOL_PATH")):
        return
    tool = (Path(sys.executable).resolve().parent / "_internal" / "app_common"
            / "exif_io" / "exiftools_win" / "exiftool.exe")
    if tool.is_file():
        os.environ["EXIFTOOL_EXE"] = str(tool)


if getattr(sys, "frozen", False):
    from birdstamp.config import get_app_resource_dir

    os.chdir(get_app_resource_dir())
    _configure_windows_exiftool()
