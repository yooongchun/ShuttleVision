"""Resolve project media and decode the original on the preview's frame grid."""

import subprocess
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import vision as v
from .vision import cv, np


def dimensions(path):
    cap = v.capture(path)
    try:
        w, h = int(cap.get(cv.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
        if w < 2 or h < 2:
            raise ValueError("无法读取原片分辨率")
        return [w, h]
    finally:
        cap.release()


def master(d, info):
    # Direct and legacy projects have only video.mp4. Never silently upscale a proxy.
    if info.get("quality") == "proxy":
        reference = info.get("sourcePath")
        if reference:
            path = Path(reference).expanduser()
            if not path.is_file():
                raise ValueError("项目引用的原片不存在或无法访问，请恢复原文件后重试")
            return path
        path = d / "source.mp4"
        if not path.is_file():
            raise ValueError("项目原片 source.mp4 缺失，请还原原片后重试")
        return path
    return d / "video.mp4"


def size(info, path=None):
    """Return the export resolution, deriving it from the media if metadata is absent."""
    key = "sourceSize" if info.get("quality") == "proxy" else "size"
    value = info.get(key)
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return value
    if path is not None:
        return dimensions(path)
    raise ValueError("项目记录缺少视频分辨率信息")


def audio_filters(info, first=None, stop=None, *, denoise=False):
    """Audio filter expression for export or preview clips."""
    filters = []
    if denoise:
        filter_chain = v.audio_filter(True)
        if filter_chain:
            filters.append(filter_chain)
    if first is not None and stop is not None:
        filters.append(f"atrim=start={first}:end={stop},asetpts=PTS-STARTPTS")
    return ",".join(filters)


def denoised_video(d, info, *, original=False):
    """Return (generating on demand) an audio-denoised copy of a replay.

    The video stream is copied so resolution, frame rate and duration stay
    identical; only the audio stream is filtered and re-encoded to AAC. The
    source file is never modified. ``original=True`` produces the denoised
    counterpart of the retained original for the full-resolution viewer.
    """
    if original:
        if info.get("quality") != "proxy":
            raise ValueError("当前项目没有保留原片")
        source = master(d, info)
    else:
        source = d / "video.mp4"
    if not source.is_file():
        raise ValueError("缺少回放文件")
    dest = d / ("source-denoised.mp4" if original else "video-denoised.mp4")
    try:
        if dest.is_file() and dest.stat().st_mtime >= source.stat().st_mtime:
            return dest
    except OSError:
        pass
    audio = v.audio_filter(True)
    args = [
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        "mov",
        "-i",
        source,
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "copy",
    ]
    if audio:
        args += ["-af", audio]
    args += ["-c:a", "aac", "-movflags", "+faststart"]
    tmp = dest.with_name(f"{dest.stem}.{uuid.uuid4().hex}.writing.mp4")
    try:
        v.ff([*args, tmp])
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def video_input(path, fps, first, stop):
    """Seek near the interval but retain global PTS for fps rounding (including VFR)."""
    seek = max(0, first / fps - 1)
    args = ["-copyts", "-start_at_zero", "-ss", seek, "-protocol_whitelist", "file,pipe",
            "-f", "mov", "-i", path]
    rate = v.frame_rate(fps)
    # Only the initial interval may need padding before the very first video PTS.
    zero = ":start_time=0" if not seek else ""
    filters = (f"fps={rate}{zero},trim=start_pts={first}:end_pts={stop},"
               "setpts=PTS-STARTPTS,scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1")
    return args, filters


@dataclass(frozen=True)
class Original:
    path: Path
    fps: float
    width: int
    height: int
    count: int
    proxy: Path | None = None

    @contextmanager
    def frames(self, first, stop):
        args, filters = video_input(self.path, self.fps, first, stop)
        cmd = [v.FF, "-nostdin", "-v", "error", *args, "-map", "0:v:0", "-vf", filters,
               "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
        with subprocess.Popen(list(map(str, cmd)), stdout=subprocess.PIPE) as proc:
            def read():
                length = self.width * self.height * 3
                for _ in range(first, stop):
                    buf = proc.stdout.read(length)
                    if len(buf) != length:
                        raise ValueError("原片区间解码不完整，请检查原片及时间戳")
                    yield np.frombuffer(buf, np.uint8).reshape(self.height, self.width, 3)
            try:
                yield read()
            finally:
                proc.stdout.close()
            if proc.wait():
                raise ValueError("原片解码失败")


def inference_video(d, info):
    path = master(d, info)
    if info.get("quality") != "proxy":
        return path
    w, h = size(info, path)
    return Original(
        path, info["fps"], w - w % 2, h - h % 2,
        round(info["duration"] * info["fps"]), d / "video.mp4",
    )


@contextmanager
def frames(video, first, stop):
    """Present the same absolute [first, stop) contract to both inference models."""
    if isinstance(video, Original):
        with video.frames(first, stop) as stream:
            yield stream
        return
    cap = v.capture(video)
    try:
        if first:
            cap.set(cv.CAP_PROP_POS_FRAMES, first)
            at = round(cap.get(cv.CAP_PROP_POS_FRAMES))
            if at > first:
                raise ValueError("回放定位不准确")
            for _ in range(at, first):
                if not cap.grab():
                    raise ValueError("回放定位失败")

        def read():
            for _ in range(first, stop):
                ok, frame = cap.read()
                if not ok:
                    raise ValueError("回放分段读取不完整")
                yield frame
        yield read()
    finally:
        cap.release()
