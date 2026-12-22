"""Local shuttle analysis. All video times refer to the normalized playback file."""

import os
import sys
import subprocess
import json
import math
import hashlib
from fractions import Fraction

from ..runtime_paths import DATA, LOCAL, ROOT, WORK, MODELS as MODELS, find_ffmpeg

if (WORK / "opencv").is_dir():
    sys.path.append(str(WORK / "opencv"))
import cv2 as cv
import numpy as np
from scipy.signal import find_peaks

FF = find_ffmpeg()
DATA.mkdir(parents=True, exist_ok=True)
CALIBRATIONS = LOCAL.get("calibrations", {})
# Every per-frame threshold below was tuned at this rate. Replays keep the frame rate of
# the upload, so frame counts and per-frame pixel rates are converted through these two.
BASE_FPS = 30
cv.setNumThreads(2)


def nframes(n, fps):
    """n frames at the tuning rate, counted in frames of a video at fps (at least one)."""
    return max(1, round(n * fps / BASE_FPS))


def pace(amount, fps):
    """A per-frame amount tuned at BASE_FPS, expressed per frame at fps."""
    return amount * BASE_FPS / fps


def usable(fps):
    return math.isfinite(fps) and 1 <= fps <= 240


# Old "original" projects contain a full-size H.264 transcode, not an untouched source.
QUALITY = {
    "proxy": dict(replay=18, overlay=14, export=14),
    "direct": dict(overlay=14, export=14),
    "original": dict(replay=14, overlay=12, export=14),
    "compact": dict(replay=16, overlay=15, export=18),
}
# Adaptive wavelet denoising removes steady venue fan/air-conditioning noise while
# preserving the short broadband transients of badminton hits.  A high-pass stage
# cuts low-frequency rumble and fan hum first.
AUDIO_DENOISE_FILTER = (
    "highpass=f=70,afwtdn=sigma=0.05:levels=6:percent=85:adaptive=1"
)
AUDIO_DENOISE_FALLBACK = "highpass=f=70,afftdn=nr=18:nf=-40:tn=1:gs=5"
_FILTER_SUPPORT = {}


def load_net(path, digest):
    # OpenCV's native path handling differs across systems, especially on Windows.
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError(f"{path.name} 权重校验失败")
    from .inference import Network

    return Network(payload, cv)


def capture(path):
    # Prefer a consistent MP4 time base; fall back to the native backend if needed.
    cap = cv.VideoCapture(str(path), cv.CAP_FFMPEG)
    if not cap.isOpened():
        cap.release()
        cap = cv.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise ValueError("OpenCV 无法打开回放，请检查视频解码支持和目录权限")
    return cap


def save(path, data):
    tmp = path.with_suffix(".writing")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
        encoding="utf8",
    )
    tmp.replace(path)


def ff(args):
    if not FF:
        raise RuntimeError("未找到 FFmpeg")
    return subprocess.run(
        [FF, "-nostdin", "-hide_banner", "-v", "error", "-y", *map(str, args)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    ).stdout


def source_fps(path):
    """Frame rate of an upload; unusable metadata falls back to the tuning rate."""
    cap = capture(path)
    try:
        fps = cap.get(cv.CAP_PROP_FPS)
    finally:
        cap.release()
    return fps if usable(fps) else BASE_FPS


def frame_rate(fps):
    return str(Fraction(fps).limit_denominator(1001))


def _supports_filter(name):
    if name in _FILTER_SUPPORT:
        return _FILTER_SUPPORT[name]
    if not FF:
        _FILTER_SUPPORT[name] = False
        return False
    try:
        result = subprocess.run(
            [FF, "-nostdin", "-hide_banner", "-filters"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=True,
        )
        found = any(name in line.split()[1:2] for line in result.stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        found = False
    _FILTER_SUPPORT[name] = found
    return found


def audio_filter(denoise=False):
    """Return the audio filter chain for imports that request fan-noise reduction."""
    if not denoise:
        return ""
    if _supports_filter("afwtdn"):
        return AUDIO_DENOISE_FILTER
    if _supports_filter("afftdn"):
        return AUDIO_DENOISE_FALLBACK
    return ""


def normalize(src, dest, fps=None, quality="compact", *, denoise=False):
    # Keep the source rate. The filter only regularises variable frame rates to a constant
    # one, so every source frame survives unless its timestamps were irregular.
    if quality not in QUALITY:
        raise ValueError("未知画质选项")
    fps = source_fps(src) if fps is None else fps
    if quality == "direct":
        raise ValueError("原片直读无需转码")
    if quality == "proxy":
        fit = "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
    elif quality == "compact":
        fit = "scale=1280:720:force_original_aspect_ratio=decrease:force_divisible_by=2"
    else:
        fit = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    args = [
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        "mov",
        "-i",
        src,
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-vf",
        f"{fit},setsar=1,fps={frame_rate(fps)}:start_time=0",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        QUALITY[quality]["replay"],
        "-threads",
        "4",
        "-g",
        nframes(30, fps),
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
    ]
    if denoise:
        filter_chain = audio_filter(True)
        if filter_chain:
            args += ["-af", filter_chain]
    args += ["-movflags", "+faststart", dest]
    ff(args)


def transients(path):
    if not FF:
        return []
    # Retain only 100 envelope samples per second, not an entire match of raw PCM.
    parts = []
    carry = b""
    last = None
    with subprocess.Popen(
        [
            FF,
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        while block := proc.stdout.read(32000):
            chunk = carry + block
            end = len(chunk) // 320 * 320
            carry = chunk[end:]
            if not end:
                continue
            samples = np.frombuffer(chunk[:end], dtype="<i2").astype(np.float32)
            delta = np.diff(samples, prepend=samples[0] if last is None else last)
            last = samples[-1]
            parts.append(np.sqrt((delta.reshape(-1, 160) ** 2).mean(1) + 1))
        if proc.wait() or not parts:
            return []
    amp = np.concatenate(parts)
    if len(amp) < 20:
        return []
    local = np.convolve(amp, np.ones(101) / 101, "same")[: len(amp)]
    peaks, _ = find_peaks(amp / (local + 1), height=2.8, distance=20, prominence=1.5)
    return (peaks / 100).tolist()


def candidates(prev, img, nxt):
    # A flying shuttle is a small local maximum that changes against both neighbours.
    h, w = img.shape
    motion = cv.subtract(img, cv.max(prev, nxt))
    if cv.countNonZero(cv.threshold(motion, 24, 255, cv.THRESH_BINARY)[1]) > 0.025 * w * h:
        return [], True
    high = cv.subtract(img, cv.blur(img, (19, 19)))
    mask = (motion > 15) & (high > 17) & (img > 102)
    contours, _ = cv.findContours(mask.astype("uint8"), cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE)
    pts = []
    for c in contours:
        x, y, a, b = cv.boundingRect(c)
        if (
            min(a, b) < 2
            or max(a, b) > 32
            or a * b < 6
            or a * b > 390
            or x < 4
            or y < 4
            or x + a > w - 4
            or y + b > h - 4
        ):
            continue
        patch = motion[y : y + b, x : x + a]
        strength = float(patch.max())
        if strength < 26:
            continue
        # Suppress isolated bright parts of larger moving objects (shoes, shirts).
        r = motion[max(0, y - 9) : y + b + 9, max(0, x - 9) : x + a + 9]
        outside = np.count_nonzero(r > 22) - np.count_nonzero(patch > 22)
        q = min(1.35, strength / 85) * min(1, a * b / 15) * math.exp(-outside / 52)
        if q > 0.13:
            pts.append((q, (x + a * 0.5) * 1280 / w, (y + b * 0.5) * 1280 / w))
    return sorted(pts, reverse=True)[:22], False


def link(frames, fps):
    """Build short tracks with a constant velocity predictor; never bridge long gaps."""
    active = []
    keep = []
    for i, pts in enumerate(frames + [None]):
        still = []
        for tr in active:
            if pts is not None and i - tr[-1][0] <= nframes(3, fps):
                still.append(tr)
                continue
            if len(tr) < nframes(4, fps):
                continue
            a = np.array(tr)
            length = np.linalg.norm(np.ptp(a[:, 1:3], axis=0))
            speed = np.linalg.norm(np.diff(a[:, 1:3], axis=0), axis=1) / np.diff(a[:, 0])
            if length > 40 and np.median(speed) > pace(3.6, fps) and a[:, 3].mean() > 0.24:
                keep.append(tr)
        active = still
        if not pts:
            continue
        taken = set()
        used = set()
        pairs = []
        for k, tr in enumerate(active):
            f, x, y, q = tr[-1]
            dt = i - f
            if len(tr) > 1:
                g, u, v, _ = tr[-2]
                vx = (x - u) / (f - g)
                vy = (y - v) / (f - g)
                tol = (7 + 0.27 * math.hypot(vx, vy)) * dt
            else:
                vx = vy = 0
                tol = pace(145, fps) * dt
            for j, (p, a, b) in enumerate(pts):
                d = math.hypot(a - x - vx * dt, b - y - vy * dt)
                if d > tol or math.hypot(a - x, b - y) < pace(1.7, fps):
                    continue
                cost = d / tol + pace(0.16, fps) * dt - 0.23 * p + (0.96 if len(tr) == 1 else 0)
                pairs.append((cost, k, j))
        for _, k, j in sorted(pairs):
            if k in used or j in taken:
                continue
            used.add(k)
            taken.add(j)
            q, x, y = pts[j]
            active[k].append((i, x, y, q))
        for j, (q, x, y) in enumerate(pts):
            if j not in taken:
                active.append([(i, x, y, q)])
    # At most one observation per frame, favour long, coherent flights over local clutter.
    if os.getenv("VISION_QA"):
        save(ROOT / "checks" / "tracks.json", keep)
    return flights(keep, fps)


def flights(keep, fps):
    # Reject tracks of shoes and jerseys: an airborne target should have smooth
    # velocity, significant displacement and very little local foreground clutter.
    # Speeds, accelerations and frame counts are expressed per BASE_FPS frame so that
    # the same flight is judged identically whatever the replay rate. Accelerations
    # are taken one BASE_FPS frame apart: over adjacent frames at a higher rate they
    # would mostly measure position noise.
    s = fps / BASE_FPS
    step = nframes(1, fps)
    chosen = []
    for tr in keep:
        a = np.array(tr)
        f, x, y, q = a.T
        vel = np.diff(a[:, 1:3], axis=0) / np.diff(f)[:, None]
        # For each point, the first one at least `step` frames later, and its velocity.
        ahead = np.searchsorted(f, f + step)
        known = ahead < len(f)
        later = np.zeros(len(f), bool)
        later[known] = ahead[ahead[known]] < len(f)
        wide = np.zeros((len(f), 2))
        wide[known] = (a[ahead[known], 1:3] - a[known, 1:3]) / (f[ahead[known]] - f[known])[:, None]
        if later.any():
            change = np.linalg.norm(wide[ahead[later]] - wide[later], axis=1)
            jerk = np.median(change) * s * s / step
        else:
            jerk = 0.0
        span = np.hypot(np.ptp(x), np.ptp(y))
        speed = np.median(np.linalg.norm(vel, axis=1)) * s
        if (
            len(a) < nframes(5, fps)
            or span < 85
            or speed < 5
            or jerk > max(2.65, speed * 0.21)
            or q.mean() < 0.58
        ):
            continue
        if min(y) > 285 and (min(y) > 370 or speed < 14 or jerk > 2.1):
            continue
        if min(y) > 205 and (np.ptp(y) < 55 or q.mean() < 0.85):
            continue
        if np.max(np.linalg.norm(vel, axis=1)) * s > 215:
            continue
        rank = q.mean() * min(16, len(a) * s) * min(1, span / 165) / (1 + jerk * 0.25)
        if rank > 1.3:
            chosen.append((rank, tr))
    best = {}
    for idx, (_, tr) in enumerate(sorted(chosen, reverse=True)):
        for i, x, y, q in tr:
            best.setdefault(i, [i, round(x, 1), round(y, 1), idx])
    return [best[i] for i in sorted(best)]


def probe(path):
    """Metadata only — no per-frame ball tracking (RallyCut handles segmentation)."""
    cap = capture(path)
    try:
        n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
        h = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
        w = int(cap.get(cv.CAP_PROP_FRAME_WIDTH))
        fps = cap.get(cv.CAP_PROP_FPS)
    finally:
        cap.release()
    if not w or n < 2:
        raise ValueError("无法解码此视频")
    if not usable(fps):
        fps = BASE_FPS
    return dict(
        width=1280,
        height=round(h * 1280 / w, 4) if w else h,
        size=[w, h],
        duration=round(n / fps, 4),
        fps=fps,
        points=[],
        cuts=[],
        audio=[],
    )


def detect(path, report, *, direct=False):
    cap = capture(path)
    n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    h = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
    w = int(cap.get(cv.CAP_PROP_FRAME_WIDTH))
    fps = cap.get(cv.CAP_PROP_FPS)
    if not cap.isOpened() or not w:
        raise ValueError("无法解码此视频")
    if not usable(fps):
        fps = BASE_FPS
    # Analysis always works on a 1280-wide view, whatever the replay resolution is.
    view = (1280, round(h * 1280 / w)) if w != 1280 else None
    prev = img = None
    frames = [[]]
    count = 0
    cuts = []
    last = None
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if direct and abs(cap.get(cv.CAP_PROP_POS_MSEC) * fps / 1000 - count) > 0.5:
            cap.release()
            raise ValueError("原片时间戳不规则或无法校验，请改用智能代理")
        count += 1
        gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
        if view:
            gray = cv.resize(gray, view, interpolation=cv.INTER_AREA)
        thumb = cv.resize(gray, (96, 54), interpolation=cv.INTER_AREA)
        if last is not None and cv.mean(cv.absdiff(thumb, last))[0] > 13:
            cuts.append(len(frames))
        last = thumb
        if prev is not None:
            pts, cut = candidates(prev, img, gray)
            frames.append(None if cut else pts)
            if cut:
                cuts.append(len(frames) - 1)
        prev, img = img, gray
        if len(frames) % nframes(30, fps) == 0:
            report(
                23 + int(65 * len(frames) / max(1, n)),
                "追踪球影 · %.0f / %.0f 秒" % (len(frames) / fps, n / fps),
            )
    cap.release()
    if direct and n and count != n:
        raise ValueError("原片解码不完整，请改用智能代理")
    if len(frames) < 6:
        raise ValueError("视频太短")
    return dict(
        width=1280,
        height=h * 1280 / w,
        size=[w, h],
        duration=round((len(frames) + 1) / fps, 4),
        fps=fps,
        points=link(frames, fps),
        cuts=sorted(set(cuts)),
        audio=transients(path),
    )


# Far left, far right, near right, near left in court coordinates (metres).
COURT = [[-3.05, 6.7], [3.05, 6.7], [3.05, -6.7], [-3.05, -6.7]]


def geometry(corners, height):
    H = cv.getPerspectiveTransform(np.float32(COURT), np.float32(corners))
    if (
        not cv.isContourConvex(np.float32(corners))
        or abs(cv.contourArea(np.float32(corners))) < 12000
    ):
        raise ValueError("请按提示顺序标定四个角，避免交叉或重合")
    # Intrinsics: square pixels, principal point near image centre. Estimate focal
    # length from orthogonality of ground directions, fallback for frontal views.
    T = np.array([[1, 0, -640], [0, 1, -height / 2], [0, 0, 1.0]])
    u, v, _ = (T @ H).T
    f2 = -np.dot(u[:2], v[:2]) / (u[2] * v[2] + 1e-12)
    f = math.sqrt(f2) if 450**2 < f2 < 3500**2 else 1200
    K = np.array([[f, 0, 640], [0, f, height / 2], [0, 0, 1]])
    a, b, c = np.linalg.solve(K, H).T
    z = np.cross(a, b)
    z *= math.sqrt(np.linalg.norm(a) * np.linalg.norm(b)) / np.linalg.norm(z)
    if (K @ z)[1] - height / 2 * z[2] > 0:
        z = -z
    return H, K @ z


def on_floor(H, x, y):
    p = np.linalg.solve(H, [x, y, 1])
    return (p[:2] / p[2]).round(3).tolist()


def reconstruct(info, corners):
    """Regularized single-view fit, not measured 3-D. Integrate gravity + drag."""
    from scipy.optimize import least_squares

    H, z = geometry(corners, info["height"])
    result = []
    groups = {}
    from .camera import stable

    for p in stable(info)["points"]:
        groups.setdefault(p[3], []).append(p[:3])
    for track in groups.values():
        if len(track) < 5:
            continue
        a = np.array(track)
        t = (a[:, 0] - a[0, 0]) / info["fps"]
        if max(np.diff(t)) > 0.14:
            continue

        # Analytic approximation of velocity decay along the initial direction.
        # Fit with fixed drag; approximate gravity drop with a separate time term.
        def flight(p):
            speed = np.linalg.norm(p[3:])
            k = 0.2 * speed + 1e-6
            xyz = p[:3] + np.log1p(k * t[:, None]) / k * p[3:]
            xyz[:, 2] -= 4.4 * t * t
            return xyz

        def residual(p):
            xyz = flight(p)
            x, y, h = xyz.T
            proj = xyz[:, :2] @ H[:, :2].T + H[:, 2] + h[:, None] * z
            uv = proj[:, :2] / np.maximum(0.08, proj[:, 2:])
            prior = np.r_[
                np.maximum(abs(x) - 3.25, 0),
                np.maximum(abs(y) - 6.9, 0),
                np.minimum(h, 0) * 3,
                np.maximum(h - 9, 0),
                np.maximum(1.5 - h, 0) * np.exp(-abs(y) * 2),
            ]
            return np.r_[((uv - a[:, 1:]) / 6).ravel(), prior * 2, p[3:] / 35, (h.mean() - 2.5) / 2]

        # Try both travel directions: lateral motion alone does not determine depth.
        fits = [least_squares(residual, [0, -2 * s, 2, 0, 10 * s, 2], max_nfev=26) for s in (-1, 1)]
        fit = min(fits, key=lambda r: r.cost)
        xyz = flight(fit.x)
        if (
            np.sqrt(np.mean(fit.fun[: 2 * len(t)] ** 2)) > 4
            or abs(xyz[:, 0]).max() > 5
            or abs(xyz[:, 1]).max() > 9
            or xyz[:, 2].min() < -0.6
        ):
            continue
        for r, p in zip(track, xyz):
            result.append([r[0], *p.round(3).tolist()])
    return sorted(result)


def segment(info):
    fps = info["fps"]
    pts = info["points"]
    cuts = set(info["cuts"])
    transitions = {c for c in cuts if all(c + j in cuts for j in range(nframes(7, fps)))}
    audio = np.array(info["audio"]) * fps
    groups = []
    prev = -999
    for p in pts:
        f = p[0]
        gap = f - prev
        if gap > nframes(48, fps):
            bridge = np.count_nonzero((audio > prev) & (audio < f)) >= 1
        else:
            bridge = True
        # A high clear often leaves the frame. Do not split while it re-enters
        # from above and there are supporting audio events in the gap.
        high_return = (
            groups and groups[-1][-1][2] < 0.37 * info["height"] and p[2] < 0.15 * info["height"]
        )
        if (
            not groups
            or gap > nframes(85 if high_return else 66, fps)
            or not bridge
            or (gap > nframes(3, fps) and any(prev < c <= f for c in transitions))
            or (
                gap > nframes(3, fps)
                and any(prev < c <= f for c in cuts)
                and groups
                and math.dist(p[1:3], groups[-1][-1][1:3]) > pace(65, fps) * gap
            )
        ):
            groups.append([])
        groups[-1].append(p)
        prev = f
    rallies = []
    for g in groups:
        if len(g) < nframes(9, fps):
            continue
        a, b = g[0][0], g[-1][0]
        # Store the first through last observed frames, not the preview/export handles.
        start = a / fps
        end = min(info["duration"], b / fps)
        last = g[-1]
        land = None
        # Require an uninterrupted approach. A missing frame immediately before
        # the end often means the tracker switched to the player's racket.
        back = nframes(4, fps)
        if (
            len(g) > back
            and last[3] == g[-back][3]
            and last[0] - g[-(back - 1)][0] == back - 1
            and last[2] > info["height"] * 0.51
            and last[2] - g[-back][2] > 12
        ):
            land = last[:3]
        if info.get("engine") == "tracknet":
            # A trailing roll is not the contact frame. Never auto-score just
            # because the network lost the target at a player's racket.
            land = next(
                (p for p in reversed(info["bounces"]) if max(a, b - nframes(48, fps)) <= p[0] <= b),
                None,
            )
            if land:
                end = min(end, land[0] / fps + 1.1)
        rallies.append(
            dict(start=start, end=end, land=land, winner="", verified=False)
        )
    if not rallies:
        rallies = [
            dict(start=0, end=info["duration"], land=None, winner="", verified=False, fallback=True)
        ]
    return rallies


def review(info):
    H = geometry(info["corners"], info["height"])[0] if info["corners"] else None
    from bisect import bisect_left

    from .camera import matrices, unwarp
    from .scoring import timeline

    mats = matrices(info)
    # Workflow projects need floor positions but no score inference. Keep existing
    # legacy score fields intact rather than rewriting them during an edit.
    if "workflow" in info:
        for r in info["rallies"]:
            r["zone"] = None
            if H is not None and r.get("land"):
                at, x, y = r["land"]
                r["zone"] = on_floor(H, *unwarp(mats, at, [x, y]))
        info["floor"] = H.round(6).tolist() if H is not None else None
        return info
    frames = [p[0] for p in info["points"]]
    xyz = {p[0]: p[1:] for p in info["xyz"]}
    for r in info["rallies"]:
        r.update(zone=None, suggestion="", basis="", confidence="")
        if H is None:
            continue
        limit = 3.05 if info["doubles"] else 2.59
        if r["land"]:
            x, y = on_floor(H, *unwarp(mats, r["land"][0], r["land"][1:]))
            r["zone"] = [x, y]
            kind = "确认" if r.get("verified") else "候选"
            over = max(abs(x) - limit, abs(y) - 6.7)
            # At the net the side is ambiguous; far outside is not a real bounce.
            if abs(y) > 0.45 and abs(x) <= 6 and abs(y) <= 10:
                far = "远" if y > 0 else "近"
                if over > 0.25:
                    # Landed out: the side it fell on wins the point.
                    r["suggestion"] = "B" if y > 0 else "A"
                    r["basis"] = f"{kind}落点在{far}场界外约 {over:.1f} 米"
                    r["confidence"] = "high" if r.get("verified") else "low"
                else:
                    r["suggestion"] = "A" if y > 0 else "B"
                    r["basis"] = f"{kind}落点在{far}场界内，距网 {abs(y):.1f} 米"
                    r["confidence"] = "high" if r.get("verified") and over < -0.15 else "low"
            else:
                r["basis"] = f"{kind}落点在网前或离场地过远，分不清得分方"
            continue
        # No floor contact was confirmed: use where the shuttle was last seen.
        fps = info["fps"]
        end = bisect_left(frames, round(r["end"] * fps))
        if not end or frames[end - 1] < round(r["start"] * fps):
            continue
        f, x, y, _ = info["points"][end - 1]
        q = xyz.get(f)
        height = None
        if q and -0.15 <= q[2] <= 3.5 and abs(q[0]) <= 5 and abs(q[1]) <= 9:
            lateral, side, height = q[0], q[1], max(q[2], 0.0)
        else:
            # Without a usable 3-D fit only the ground projection is left. It is the
            # farthest point along the view ray, so it only proves "near side".
            lateral, side = on_floor(H, *unwarp(mats, f, [x, y]))
            if abs(lateral) > 5 or not -9 <= side <= 2.0:
                continue
        if abs(side) < 2.0:
            # Checked against a manually scored rally: within the front service
            # line one camera cannot tell which side of the net the shuttle fell.
            r["basis"] = "球最后出现在网前 2 米内，单摄像头分不清落在哪一侧"
            continue
        far = "远" if side > 0 else "近"
        over = max(abs(side) - 6.7, abs(lateral) - limit)
        outside = height is not None and over > 0.35
        # In: the side it fell on loses. Out: the side it fell on wins.
        r["suggestion"] = ("B" if side > 0 else "A") if outside else ("A" if side > 0 else "B")
        if height is None:
            r["basis"] = f"球最后出现在{far}场（地面投影距网约 {abs(side):.1f} 米，高度未知）"
        elif outside:
            r["basis"] = f"球最后出现在{far}场界外约 {over:.1f} 米"
        else:
            r["basis"] = f"球最后出现在{far}场，距网约 {abs(side):.1f} 米，离地约 {height:.1f} 米"
        r["confidence"] = "high" if height is not None and height <= 0.6 and over < -0.35 else "low"
    # Floor homography of the calibration view, used to draw paths on the video.
    info["floor"] = H.round(6).tolist() if H is not None else None
    info["timeline"] = timeline(info)
    return info


def finish(info, name, sha, report, quality="compact"):
    report(90, "提取回合与候选落点")
    info.update(
        name=name,
        sha=sha,
        quality=quality,
        rallies=segment(info),
        corners=None,
        xyz=[],
        initial=[0, 0],
        doubles=False,
    )
    # Calibration and 3-D fitting are explicit follow-up steps, never import work.
    info["floor"] = None
    return info
