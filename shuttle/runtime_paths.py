"""Shared paths and dependency discovery. Only standard-library imports at startup."""

import hashlib
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "local.json"
LOCAL = json.loads(CONFIG.read_text(encoding="utf-8-sig")) if CONFIG.is_file() else {}


def project_path(value):
    return (ROOT / Path(value).expanduser()).resolve()


def user_data_dir():
    """Writable per-user data directory for installations whose folder is read-only."""
    if sys.platform == "win32":
        base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "ShuttleVision" / "data"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ShuttleVision" / "data"
    base = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "shuttlevision" / "data"


def resolve_data_dir(project_dir, fallback=user_data_dir):
    """Prefer ``<project>/data``; fall back to the user profile when it is not writable."""
    project_dir = Path(project_dir)
    try:
        project_dir.mkdir(parents=True, exist_ok=True)
        probe = project_dir / (".write-" + uuid.uuid4().hex)
        probe.write_bytes(b"")
        probe.unlink()
        return project_dir
    except OSError:
        return Path(fallback())


WORK = project_path(os.getenv("RALLY_TOOLS") or LOCAL.get("tools", "tools"))
DATA_IS_FALLBACK = False
if os.getenv("SHUTTLE_DATA"):
    DATA = project_path(os.getenv("SHUTTLE_DATA"))
else:
    DATA = resolve_data_dir(project_path("data"))
    DATA_IS_FALLBACK = DATA != project_path("data")
MODELS = project_path(os.getenv("SHUTTLE_MODELS") or "models")


def bundled_runtime(root=ROOT):
    """Return the embedded Python executable shipped in a portable package, if any."""
    executable = "python.exe" if os.name == "nt" else "bin/python3"
    candidate = Path(root) / "runtime" / executable
    return candidate if candidate.is_file() else None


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
