"""Huji badminton classifiers: frame sampling, dense NCNN inference and play-window merging.

The two classifiers are copied unmodified from hhoao/huji-algorithm (AGPL-3.0
metadata). Inference is local via the optional ``ncnn`` runtime. Callers keep
the existing RallyCut and motion-tracker fallbacks when the runtime or models
are missing.
"""

from collections import deque
import hashlib
import os
from pathlib import Path
import sys

from ..core import vision as v
from ..core.vision import cv, np

KINDS = ("singles", "doubles")
LABELS = {0: "pickball", 1: "playball", 2: "transition"}
INPUT = 640
SAMPLE_FPS = 6
WINDOW_SECONDS = 2.0
WINDOW_COUNT = 6

# Upstream model digests at hhoao/huji-algorithm (resources/ncnn_models/badminton).
FILES = {
    "model.ncnn.param": "69a014f1925f07d482f7b2e037b49eea21c4ee86f8851ee1d15389088494a1a6",
    "singles/model.ncnn.bin": "34a58a11762e1575d94d93807a16fc7056c342b6b8a0867b61ffbede0c75d358",
    "doubles/model.ncnn.bin": "cdd8a49a12a745a9c80a05c3ddfa655821acca51985889663f519b901dc89506",
    "singles/metadata.yaml": "ef3fb0da08bd38aa523dd9fa85d3550bce2dd0c3c56afe705effc0f90ce579d1",
    "doubles/metadata.yaml": "9c8d755938c2130ddae4fb5f4a29583af53c27b7e29641f011fcdc76d906bcf9",
}


def base_dir():
    return Path(v.MODELS) / "huji"


def model_path(kind):
    return base_dir() / kind / "model.ncnn.param"


def available(kind):
    return model_path(kind).is_file() and model_path(kind).with_name("model.ncnn.bin").is_file()


def _sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify_models(kind=None):
    """Check downloaded files against upstream digests; returns missing/bad paths."""
    kinds = KINDS if kind is None else (kind,)
    problems = []
    for name, digest in FILES.items():
        if name == "model.ncnn.param":
            paths = [base_dir() / kind_name / "model.ncnn.param" for kind_name in kinds]
        elif "/" in name:
            owner = name.split("/", 1)[0]
            if owner not in kinds:
                continue
            paths = [base_dir() / name]
        else:
            paths = []
        for path in paths:
            if not path.is_file() or _sha256(path) != digest:
                problems.append(path)
    return problems


def _load(kind):
    if kind not in KINDS:
        raise ValueError("未知 Huji 模型类型")
    if not available(kind):
        raise FileNotFoundError(f"缺少 Huji {kind} 模型")
    problems = verify_models(kind)
    if problems:
        raise ValueError("Huji 模型校验失败，请重新运行 --setup：" + problems[0].name)
    # Optional local wheels live in tools/ncnn; normal --setup installs ncnn in .venv.
    for directory in (Path(v.ROOT) / "tools" / "ncnn", Path(v.WORK) / "ncnn"):
        if directory.is_dir() and str(directory) not in sys.path:
            sys.path.append(str(directory))
    try:
        import ncnn
    except ImportError as exc:
        raise RuntimeError("未安装 ncnn，无法运行 Huji 分类器") from exc
    net = ncnn.Net()
    try:
        net.opt.num_threads = max(1, min(8, int(os.getenv("SHUTTLE_HUJI_THREADS", "4"))))
    except (TypeError, ValueError):
        net.opt.num_threads = 4
    if net.load_param(str(model_path(kind))) or net.load_model(str(model_path(kind).with_name("model.ncnn.bin"))):
        raise ValueError("Huji NCNN 模型载入失败")
    return net, ncnn


def _prepare(frame, crop=None):
    h, w = frame.shape[:2]
    if crop:
        x0, y0, x1, y1 = [int(x) for x in crop]
        frame = frame[max(0, y0):min(h, y1), max(0, x0):min(w, x1)]
        h, w = frame.shape[:2]
    if not h or not w:
        raise ValueError("Huji 输入裁剪为空")
    if w < h:
        new_w, new_h = INPUT, int(INPUT * h / w)
    else:
        new_w, new_h = int(INPUT * w / h), INPUT
    im = cv.resize(frame, (new_w, new_h), interpolation=cv.INTER_LINEAR)
    ox, oy = (new_w - INPUT) // 2, (new_h - INPUT) // 2
    # uint8 RGB is required by ncnn.Mat.from_pixels and avoids unsafe float Mat layouts.
    return np.ascontiguousarray(im[oy:oy + INPUT, ox:ox + INPUT, ::-1])


def _sample_frames(video, progress=None):
    """Yield (time, frame) at ~6 fps. Use FFmpeg seek/fps pass when available."""
    from ..core import media
    cap = v.capture(video)
    try:
        n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
        h = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
        w = int(cap.get(cv.CAP_PROP_FRAME_WIDTH))
        fps = float(cap.get(cv.CAP_PROP_FPS) or 0)
    finally:
        cap.release()
    if not w or not h or not fps:
        raise ValueError("无法解码视频")
    duration = n / fps if n else 0
    total = max(1, round(duration * SAMPLE_FPS))
    if v.FF:
        original = media.Original(Path(video), SAMPLE_FPS, w - w % 2, h - h % 2, total)
        with original.frames(0, total) as stream:
            for i, frame in enumerate(stream):
                yield round(i / SAMPLE_FPS, 3), frame
                if progress and i and i % 30 == 0:
                    progress(i / SAMPLE_FPS)
        if progress:
            progress(duration)
        return
    # Portable fallback when FFmpeg is unavailable (uses OpenCV frame stepping).
    cap = v.capture(video)
    try:
        step = max(1, round(fps / SAMPLE_FPS))
        index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if index % step == 0:
                yield round(index / fps, 3), frame
                if progress and index and index % (step * 30) == 0:
                    progress(index / fps)
            index += 1
        if progress:
            progress(duration)
    finally:
        cap.release()


def infer(video, kind="singles", *, crop=None, progress=None):
    """Run Huji at ~6 Hz and return dense class probabilities on the playback timeline."""
    net, ncnn = _load(kind)
    rows = []
    for t, frame in _sample_frames(video, progress=progress):
        rgb = _prepare(frame, crop)
        pix = ncnn.Mat.from_pixels(rgb, ncnn.Mat.PixelType.PIXEL_RGB, INPUT, INPUT)
        pix.substract_mean_normalize([], [1 / 255.0, 1 / 255.0, 1 / 255.0])
        ex = net.create_extractor()
        ex.input("in0", pix)
        ret, out = ex.extract("out0")
        if ret:
            raise ValueError("Huji NCNN 推理失败")
        # Copy out of ncnn-owned storage before the extractor is destroyed.
        probs = np.array(out.numpy(), dtype=np.float32, copy=True).reshape(-1)
        probs = np.clip(probs, 0, 1)
        total = float(probs.sum())
        if total > 0:
            probs /= total
        rows.append(dict(t=t, label=int(probs.argmax()), probs=probs.round(5).tolist()))
    return dict(kind=kind, fps=SAMPLE_FPS, samples=len(rows), labels=LABELS, frames=rows)


def windows(frames, *, interval=WINDOW_SECONDS, count=WINDOW_COUNT):
    """Upstream Huji continuous play classifier: dense play samples -> play windows."""
    actions = [float(f["t"]) for f in frames if int(f.get("label", 0)) == 1]
    if not actions:
        return []
    result, window, start, end = [], deque(), 0, 0
    n = len(actions)
    while end < n:
        window.append(actions[end])
        while window and window[-1] - window[0] > interval:
            window.popleft()
            start += 1
        if len(window) >= count:
            last = end
            while last + 1 < n:
                window.append(actions[last + 1])
                while window and window[-1] - window[0] > interval:
                    window.popleft()
                if len(window) >= count:
                    last += 1
                else:
                    break
            result.append([round(actions[start], 3), round(actions[last], 3)])
            end = last + 1
            start = end
            window.clear()
        else:
            end += 1
    return result


def auto_kind(video, info=None):
    """Choose single/double classifier using the bundled pose detector if possible."""
    if info and info.get("doubles") is True:
        return "doubles"
    try:
        from . import players
        if not players.MODEL.is_file():
            return "singles"
        net = v.load_net(players.MODEL, players.SHA)
        cap = v.capture(video)
        try:
            n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
            counts = []
            for fraction in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
                cap.set(cv.CAP_PROP_POS_FRAMES, max(0, int(n * fraction)))
                ok, frame = cap.read()
                if ok:
                    counts.append(len(players.detect(net, frame)))
        finally:
            cap.release()
        if counts and sorted(counts)[len(counts) // 2] >= 3:
            return "doubles"
    except Exception:
        pass
    return "singles"


def _summarize(result, kind):
    counts = {name: 0 for name in LABELS.values()}
    for frame in result["frames"]:
        counts[LABELS.get(int(frame["label"]), "pickball")] += 1
    return dict(
        model="Huji YOLO11n-cls",
        backend="ncnn CPU",
        kind=kind,
        sample_fps=SAMPLE_FPS,
        samples=result["samples"],
        counts=counts,
        window_seconds=WINDOW_SECONDS,
        window_count=WINDOW_COUNT,
        windows=windows(result["frames"]),
    )


def detect_rallies(video, scan, *, kind=None, progress=None, crop=None, info=None):
    """Return (rows, metadata) from Huji, or ([], metadata) when no play window exists."""
    if kind is None or kind == "auto":
        kind = auto_kind(video, info)
    result = infer(video, kind, crop=crop, progress=progress)
    meta = _summarize(result, kind)
    duration = float(scan.get("duration", 0) or 0)
    rows = []
    for a, b in meta["windows"]:
        start = max(0.0, float(a))
        end = min(duration, float(b)) if duration else float(b)
        if end - start >= 0.2:
            rows.append(dict(start=round(start, 3), end=round(end, 3), land=None,
                             winner="", verified=False, fallback=False, huji=kind))
    return rows, meta


def classify(video, info, *, kind=None, crop=None, progress=None):
    """Classify and remember provenance on a project; returns (info, rows)."""
    rows, meta = detect_rallies(video, {"duration": info.get("duration", 0)},
                                kind=kind, progress=progress, crop=crop)
    info["huji"] = meta
    return info, rows


def self_check(kind="singles"):
    """Exercise the NCNN network with a synthetic RGB image for launch.py --check."""
    net, ncnn = _load(kind)
    rgb = np.zeros((INPUT, INPUT, 3), dtype=np.uint8)
    pix = ncnn.Mat.from_pixels(rgb, ncnn.Mat.PixelType.PIXEL_RGB, INPUT, INPUT)
    pix.substract_mean_normalize([], [1 / 255.0, 1 / 255.0, 1 / 255.0])
    ex = net.create_extractor()
    ex.input("in0", pix)
    ret, out = ex.extract("out0")
    if ret:
        raise RuntimeError("Huji NCNN 推理失败")
    probs = np.array(out.numpy(), dtype=np.float32, copy=True).reshape(-1)
    if probs.shape != (3,) or not np.isfinite(probs).all():
        raise RuntimeError("Huji 输出维度异常")
    return probs
