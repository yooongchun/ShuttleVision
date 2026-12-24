"""Huji badminton classifiers: frame sampling, dense NCNN inference and play-window merging.

The two classifiers are copied unmodified from hhoao/huji-algorithm (AGPL-3.0
metadata). Inference is local via the optional ``ncnn`` runtime. Callers keep
the existing RallyCut and motion-tracker fallbacks when the runtime or models
are missing.
"""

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
WINDOW_GAP = 2.0
WINDOW_THRESHOLD = 0.5
WINDOW_MARGIN = 0.1
WINDOW_MIN_DURATION = 0.2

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


def _classify_frames(net, ncnn, sampled, crop=None, progress=None):
    rows = []
    for t, frame in sampled:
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
        if progress:
            progress(t)
    return rows


def infer(video, kind="singles", *, crop=None, progress=None):
    """Run Huji at ~6 Hz and return dense class probabilities on the playback timeline."""
    net, ncnn = _load(kind)
    frames = _classify_frames(net, ncnn, _sample_frames(video, progress=progress), crop, progress)
    return dict(kind=kind, fps=SAMPLE_FPS, samples=len(frames), labels=LABELS, frames=frames)


def windows(frames, *, smooth=WINDOW_SECONDS, threshold=WINDOW_THRESHOLD,
            margin=WINDOW_MARGIN, gap=WINDOW_GAP, min_duration=WINDOW_MIN_DURATION):
    """Turn dense Huji play probabilities into rally spans.

    The upstream rule required six play samples inside any two-second window and
    reset after every output.  On a low-confidence model that turns random label
    flicker into many short rallies.  Instead smooth the playball probability,
    use hysteresis so a brief dip does not cut a rally, bridge short gaps and
    drop tiny fragments.  Edge padding keeps a rally that starts or ends at the
    video boundary from being trimmed.
    """
    if not frames:
        return []
    times = np.array([float(f["t"]) for f in frames], dtype=float)
    play = []
    for f in frames:
        probs = f.get("probs")
        if isinstance(probs, (list, tuple)) and len(probs) > 1 and max(probs) > 0:
            play.append(float(probs[1]))
        else:
            play.append(1.0 if int(f.get("label", 0)) == 1 else 0.0)
    play = np.asarray(play, dtype=float)
    k = min(len(play), max(1, int(round(smooth * SAMPLE_FPS)) | 1))
    left = k // 2
    kernel = np.ones(k) / k
    padded = np.pad(play, (left, k - 1 - left), mode="constant", constant_values=0.0)
    valid = np.pad(np.ones(len(play)), (left, k - 1 - left), mode="constant", constant_values=0.0)
    weight = np.convolve(valid, kernel, mode="valid")
    smoothed = np.divide(
        np.convolve(padded, kernel, mode="valid"),
        weight,
        out=np.zeros_like(weight),
        where=weight > 0,
    )
    spans = []
    active = False
    start = 0
    for i, value in enumerate(smoothed):
        if not active and value >= threshold + margin:
            active = True
            start = i
        elif active and value < threshold - margin:
            active = False
            spans.append([times[start], times[i - 1]])
    if active:
        spans.append([times[start], times[-1]])
    merged = []
    for a, b in spans:
        if merged and a - merged[-1][1] <= gap:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    step = 1.0 / SAMPLE_FPS
    return [
        [round(float(a), 3), round(float(b), 3)]
        for a, b in merged
        if b - a + step >= min_duration
    ]


CANVAS_WIDTH = 1280


def active_counts(rows, *, min_frames=0.7, drift=10.0, edge=4.0, width=CANVAS_WIDTH):
    """Count non-background, non-edge-clipped people in sampled detection frames.

    ``rows`` is a list of ``players.detect`` results; their boxes use the
    1280-wide canvas produced by that detector regardless of the replay size,
    so ``width`` defaults to ``CANVAS_WIDTH``.  Wall posters and other static
    human-like pictures show up at almost the same box across frames; people
    clipped by the left/right frame edge are usually on adjacent courts.
    """
    frames = len(rows)
    flat = []
    for fi, det in enumerate(rows):
        for j, item in enumerate(det):
            box = [float(v) for v in item[1]]
            flat.append((fi, j, box))
    clusters = []
    for fi, j, box in flat:
        cx = box[0] + box[2] / 2
        cy = box[1] + box[3] / 2
        for cl in clusters:
            if (
                abs(cx - cl["cx"]) <= drift
                and abs(cy - cl["cy"]) <= drift
                and abs(box[2] - cl["w"]) <= 0.25 * max(1.0, cl["w"])
                and abs(box[3] - cl["h"]) <= 0.25 * max(1.0, cl["h"])
            ):
                cl["frames"].add(fi)
                cl["items"].append((fi, j, box))
                break
        else:
            clusters.append(
                dict(cx=cx, cy=cy, w=box[2], h=box[3],
                     frames={fi}, items=[(fi, j, box)])
            )
    static = set()
    need = max(3, int(np.ceil(frames * min_frames)))
    for cl in clusters:
        if len(cl["frames"]) < need:
            continue
        centers = np.asarray(
            [[box[0] + box[2] / 2, box[1] + box[3] / 2]
             for _, _, box in cl["items"]],
            dtype=float,
        )
        if np.max(np.linalg.norm(centers - np.median(centers, axis=0), axis=1)) <= drift:
            for fi, j, _ in cl["items"]:
                static.add((fi, j))
    counts = []
    for fi, det in enumerate(rows):
        count = 0
        for j, item in enumerate(det):
            if (fi, j) in static:
                continue
            x, _y, w, _h = [float(v) for v in item[1]]
            if x <= edge or x + w >= width - edge:
                continue
            count += 1
        counts.append(count)
    return counts


def kind_vote(counts):
    """Majority vote from active-player counts: singles, doubles, or None."""
    if not counts:
        return None, 0.0
    share = sum(1 for c in counts if c >= 3) / len(counts)
    if share >= 0.6:
        return "doubles", share
    if share <= 0.4:
        return "singles", share
    return None, share


def detect_kind(video, info=None):
    """Inspect sampled frames to decide singles/doubles without running Huji."""
    detail = dict(kind=None, counts=[], share=0.0, evidence=False, reason="")
    if info and info.get("doubles") is True:
        detail.update(kind="doubles", evidence=True, reason="项目已设置双打")
        return detail
    try:
        from . import players

        if not players.MODEL.is_file():
            detail["reason"] = "缺少姿态模型"
            return detail
        net = v.load_net(players.MODEL, players.SHA)
        cap = v.capture(video)
        rows = []
        try:
            n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
            for fraction in (0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9):
                cap.set(cv.CAP_PROP_POS_FRAMES, max(0, int(n * fraction)))
                ok, frame = cap.read()
                if ok:
                    rows.append(players.detect(net, frame))
        finally:
            cap.release()
        if len(rows) < 2:
            detail["reason"] = "无法读取足够画面"
            return detail
        counts = active_counts(rows)
        kind, share = kind_vote(counts)
        evidence = max(counts, default=0) >= 2
        if not evidence:
            kind = None
        detail.update(
            kind=kind,
            counts=counts,
            share=round(float(share), 3),
            evidence=evidence,
            reason=(
                "未在画面中稳定检测到球员"
                if not evidence
                else ("" if kind else "画面中人数难以稳定判断单打或双打")
            ),
        )
        return detail
    except Exception as exc:
        detail["reason"] = "姿态检测不可用：" + str(exc)[:60]
        return detail


def auto_kind(video, info=None):
    """Choose single/double classifier, or None when it cannot be determined."""
    return detect_kind(video, info)["kind"]


def _quality(frames):
    if not frames:
        return 0.0, 0.0
    probs = np.asarray(
        [f.get("probs") if isinstance(f.get("probs"), (list, tuple)) and len(f["probs"]) > 1
         else [0.0, 1.0 if int(f.get("label", 0)) == 1 else 0.0, 0.0] for f in frames],
        dtype=float,
    )
    top = float(probs.max(axis=1).mean())
    play = probs[:, 1]
    ambiguous = float(np.mean((play >= 0.3) & (play <= 0.7)))
    return top, ambiguous


def is_reliable(meta):
    """Whether the classifier was confident enough to be trusted blindly."""
    return float(meta.get("confidence", 0.0)) >= 0.75 and float(meta.get("ambiguous", 1.0)) <= 0.4


def _summarize(result, kind):
    counts = {name: 0 for name in LABELS.values()}
    for frame in result["frames"]:
        counts[LABELS.get(int(frame["label"]), "pickball")] += 1
    confidence, ambiguous = _quality(result["frames"])
    return dict(
        model="Huji YOLO11n-cls",
        backend="ncnn CPU",
        kind=kind,
        sample_fps=SAMPLE_FPS,
        samples=result["samples"],
        counts=counts,
        confidence=round(confidence, 3),
        ambiguous=round(ambiguous, 3),
        window_seconds=WINDOW_SECONDS,
        window_gap=WINDOW_GAP,
        window_threshold=WINDOW_THRESHOLD,
        window_margin=WINDOW_MARGIN,
        windows=windows(result["frames"]),
    )


def _reliability(meta):
    return float(meta.get("confidence", 0.0)) - float(meta.get("ambiguous", 1.0))


def _run_kind(video, kind, *, crop=None, progress=None):
    meta = _summarize(infer(video, kind, crop=crop, progress=progress), kind)
    meta["reliable"] = is_reliable(meta)
    return meta


def detect_rallies(video, scan, *, kind=None, progress=None, crop=None, info=None):
    """Return (rows, metadata) from Huji, or ([], metadata) when no play window exists.

    When the classifier was chosen automatically and its output is unreliable,
    try the other discipline once and keep the more confident result.  If
    neither model is reliable, return no rows so the caller can fall back to a
    motion-based segmenter instead of emitting fragmented rallies.
    """
    explicit = kind is not None and kind != "auto"
    if not explicit:
        kind = auto_kind(video, info)
        if kind is None:
            raise ValueError("无法自动判断单打或双打，请手动选择")
    meta = _run_kind(video, kind, crop=crop, progress=progress)
    if not meta["reliable"] and not explicit:
        other = "doubles" if kind == "singles" else "singles"
        if available(other):
            alt = _run_kind(video, other, crop=crop, progress=progress)
            if alt["reliable"] or _reliability(alt) > _reliability(meta):
                kind, meta = other, alt
    if not meta["reliable"] and not explicit:
        meta["fallback_reason"] = "Huji 分类置信度不足，回退其他回合切分方式"
        return [], meta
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
