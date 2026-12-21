"""Resolve project media and decode the original on the preview's frame grid."""

import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import vision as v
from vision import cv, np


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
        path = d / "source.mp4"
        if not path.is_file():
            raise ValueError("项目原片 source.mp4 缺失，请还原原片后重试")
        return path
    return d / "video.mp4"


def size(info):
    return info["sourceSize"] if info.get("quality") == "proxy" else info["size"]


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
    w, h = size(info)
    return Original(path, info["fps"], w - w % 2, h - h % 2, round(info["duration"] * info["fps"]))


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
