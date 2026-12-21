"""RallyCut (pose + audio) rally segmentation as an alternative to vision.segment().

Imported lazily by server.analyse() so the app still starts when rallycut is not
installed. On any failure the caller keeps the existing ball-tracker rallies.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
MODEL = ROOT / "models" / "yolov8n-pose" / "model.onnx"


def _ensure_ffmpeg():
    """Make 'ffmpeg' resolvable on PATH for RallyCut's subprocess calls.

    RallyCut shells out to bare ``ffmpeg``; the project resolves its own binary
    through runtime_paths.find_ffmpeg() (imageio-ffmpeg), so we symlink it into
    WORK/encoder (the project's convention) and prepend that to PATH.
    """
    from runtime_paths import WORK, find_ffmpeg

    ff = find_ffmpeg()
    if not ff:
        raise RuntimeError("未找到 FFmpeg")
    ff = str(Path(ff).resolve())
    bin_dir = WORK / "encoder"
    bin_dir.mkdir(parents=True, exist_ok=True)
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    link = bin_dir / name
    # Never clobber a real binary someone put there; only add the symlink if absent.
    if not link.exists():
        try:
            link.symlink_to(ff)
        except OSError:
            pass
    path = os.environ.get("PATH", "")
    if str(bin_dir) not in path.split(os.pathsep):
        os.environ["PATH"] = str(bin_dir) + os.pathsep + path
    return ff


def detect_rallies(video, scan, *, before=1.0, after=0.7, model=None, progress=None):
    """Return rally rows ``[{start, end, land, winner, verified}, ...]``.

    ``scan`` is the dict from vision.probe(); only 'duration' is used.
    ``progress(seconds)`` is called with the current pose-extraction time.
    Returns [] on failure so the caller can fall back to vision.segment().
    """
    from rallycut.pose import extract
    from rallycut.audio import attacks
    from rallycut.detect import detect

    _ensure_ffmpeg()
    model = Path(model or MODEL)
    if not model.is_file():
        raise FileNotFoundError(f"缺少 RallyCut 姿态模型：{model}")

    thumbnails = []
    poses = extract(str(video), model, progress=progress, thumbnails=thumbnails)
    if not poses:
        return []
    # Always run the audio pass: attacks() degrades to zeros when the recording
    # has no audio stream (probe() does not inspect audio, unlike the CLI).
    hits = attacks(str(video), len(poses))
    spans = detect(
        poses, hits, float(scan["duration"]), before, after, thumbnails=thumbnails,
    )
    return [
        dict(start=round(float(a), 3), end=round(float(b), 3),
             land=None, winner="", verified=False)
        for a, b in spans
    ]
