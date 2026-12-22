"""Shared paths and dependency discovery. Only standard-library imports at startup."""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "local.json"
LOCAL = json.loads(CONFIG.read_text(encoding="utf-8-sig")) if CONFIG.is_file() else {}


def project_path(value):
    return (ROOT / Path(value).expanduser()).resolve()


WORK = project_path(os.getenv("RALLY_TOOLS") or LOCAL.get("tools", "tools"))
DATA = project_path(os.getenv("SHUTTLE_DATA") or "data")
MODELS = project_path(os.getenv("SHUTTLE_MODELS") or "models")


def find_ffmpeg():
    """Respect explicit overrides. Discovery must not depend on the launch directory."""
    override = os.getenv("SHUTTLE_FFMPEG") or LOCAL.get("ffmpeg")
    if override:
        return str(project_path(override))
    executable = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    bundled = WORK / "encoder" / executable
    if bundled.is_file() and os.access(bundled, os.X_OK):
        return str(bundled)
    installed = shutil.which(executable)
    if installed:
        return installed
    # Finder often has a shorter PATH than Terminal.
    if sys.platform == "darwin":
        for prefix in ("/opt/homebrew/bin", "/usr/local/bin"):
            exe = Path(prefix) / executable
            if exe.is_file() and os.access(exe, os.X_OK):
                return str(exe)
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        return get_ffmpeg_exe()
    except (ImportError, RuntimeError, OSError):
        return None


def sha256_file(path):
    # hashlib.file_digest isn't in the system Python 3.10 on Ubuntu 22.04.
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()
