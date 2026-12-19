"""TrackNetV3 ONNX inference on the same time base as vision.detect."""

import time
from inference import progress
import vision as v
from vision import cv, np, nframes, pace

MODEL = v.MODELS / "tracknet3_cpu.onnx"
DIGEST = "402e5bff413ec48538eef1d8bb9ef80458756bc6a81ec006ce6f5f8bd716e3eb"
W, H, N = 512, 288, 8


def rgb(frame):
    return (
        cv.resize(frame, (W, H), interpolation=cv.INTER_AREA)[:, :, ::-1].transpose(2, 0, 1).copy()
    )


def background(path):
    cap = v.capture(path)
    images = []
    try:
        n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
        for i in np.linspace(0, max(n - 2, 0), min(25, n), dtype=int):
            cap.set(cv.CAP_PROP_POS_FRAMES, int(i))
            ok, frame = cap.read()
            if ok:
                images.append(rgb(frame))
        if not images:
            raise ValueError("无法读取回放副本")
        return np.median(images, axis=0).astype("uint8")
    finally:
        cap.release()


def peaks(heat, height):
    if not np.isfinite(heat).all():
        raise ValueError("TrackNet 输出异常")
    work = heat.copy()
    result = []
    for _ in range(3):
        _, score, _, (x, y) = cv.minMaxLoc(work)
        if score < 0.08:
            break
        x0, y0 = max(0, x - 5), max(0, y - 5)
        m = cv.moments(np.maximum(work[y0 : y + 6, x0 : x + 6] - score * 0.4, 0))
        if m["m00"] > 0:
            u, vv = x0 + m["m10"] / m["m00"], y0 + m["m01"] / m["m00"]
            result.append([round(score, 4), round(u * 1280 / W, 1), round(vv * height / H, 1)])
        cv.circle(work, (x, y), 10, 0, -1)
    return result


def infer(path, height, report):
    started = time.monotonic()
    net = v.load_net(MODEL, DIGEST)
    bg = background(path)
    cap = v.capture(path)
    n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    old = cv.getNumThreads()
    buf = np.zeros((1, 32, H, W), np.float32)
    buf[0, :3] = bg / 255.0
    out = []
    try:
        cv.setNumThreads(6)
        while True:
            frames = []
            for _ in range(N):
                ok, bgr = cap.read()
                if not ok:
                    break
                frames.append(rgb(bgr))
            if not frames:
                break
            for i in range(N):
                buf[0, 3 + i * 3 : 6 + i * 3] = frames[min(i, len(frames) - 1)] / 255.0
            net.setInput(buf)
            heat = net.forward()
            if heat.shape != (1, N, H, W):
                raise ValueError("TrackNet 热图维度异常")
            out.extend(peaks(h, height) for h in heat[0, : len(frames)])
            if len(out) % 32 == 0 or len(out) == n:
                report(
                    33 + int(54 * len(out) / max(1, n)),
                    "TrackNetV3 · " + progress(net, started, len(out), n),
                )
    finally:
        cap.release()
        cv.setNumThreads(old)
    if len(out) != n:
        raise ValueError("TrackNet 视频读取不完整")
    return {"raw": out, "seconds": round(time.monotonic() - started, 2), "backend": net.backend}


def new_tracks(raw, cuts, fps):
    """Split at cuts, abrupt direction changes and gaps before fitting 3-D."""
    blocked = set(cuts)
    step = nframes(1, fps)
    runs = []
    run = []
    for f, options in enumerate(raw):
        if f in blocked:
            run = []
            continue
        if not options:
            continue
        score, x, y = options[0]
        if score < 0.25:
            continue
        p = np.array([x, y])
        if run:
            prev = run[-1]
            dt = f - prev[0]
            vel = (p - prev[1]) / dt
            if dt > nframes(3, fps) or np.linalg.norm(vel) > pace(195, fps):
                run = []
            elif len(run) > 1:
                # The incoming velocity is compared with the one a tuning-rate step
                # earlier. Over adjacent frames at a higher rate the change is mostly
                # position noise, which would split real flights.
                i = len(run) - 1
                while i >= 0 and run[i][0] > f - step:
                    i -= 1
                j = i - 1
                while j >= 0 and run[j][0] > run[i][0] - step:
                    j -= 1
                if j >= 0:
                    prior = (run[i][1] - run[j][1]) / (run[i][0] - run[j][0])
                    speed = np.linalg.norm(prior)
                    if np.linalg.norm(vel - prior) > pace(max(12, 0.72 * speed), fps):
                        run = []
        if not run:
            runs.append(run)
        run.append((f, p, score))
    good = {}
    for k, run in enumerate(runs):
        if len(run) < nframes(3, fps) or np.mean([r[2] for r in run]) < 0.38:
            continue
        span = np.ptp(np.array([r[1] for r in run]), axis=0)
        if np.linalg.norm(span) < 18:
            continue
        for f, p, s in run:
            good[f] = [f, *p.tolist(), k, s]
    return good


def refine(path, model, classic):
    """Refine moving streaks in the replay, not the 512x288 heatmap."""
    cap = v.capture(path)
    scale = cap.get(cv.CAP_PROP_FRAME_WIDTH) / 1280
    try:
        for f in range(max(model, default=-1) + 1):
            if not cap.grab():
                break
            if f not in model or f in classic:
                continue
            _, x, y, k, s = model[f]
            ok, bgr = cap.retrieve()
            if not ok:
                continue
            left = max(0, round((x - 43) * scale))
            top = max(0, round((y - 26) * scale))
            crop = bgr[top : round((y + 26) * scale), left : round((x + 43) * scale)]
            if crop.size == 0:
                continue
            gray = cv.cvtColor(crop, cv.COLOR_BGR2GRAY)
            mask = np.uint8(gray > np.median(gray) + 30)
            _, _, stats, centers = cv.connectedComponentsWithStats(mask)
            choices = []
            for (u, w, dx, dy, size), (a, b) in zip(stats[1:], centers[1:]):
                if u == 0 or w == 0 or u + dx >= gray.shape[1] or w + dy >= gray.shape[0]:
                    continue
                if not 8 <= size / scale**2 <= 325 or min(dx, dy) < 2:
                    continue
                a = (left + a) / scale
                b = (top + b) / scale
                d = np.hypot(a - x, b - y)
                if d < min(16, 4 + max(dx, dy) / scale * 0.35):
                    choices.append((d, a, b))
            if len(choices) == 1:
                _, a, b = choices[0]
                model[f][1:3] = [round(a, 1), round(b, 1)]
    finally:
        cap.release()


def bounce_candidates(info):
    # A small upward bounce followed by little motion is stronger evidence
    # than simply using the last visible point (which may be a return).
    fps = info["fps"]
    back = nframes(2, fps)
    points = {p[0]: p for p in info["points"]}
    result = []
    for f, (_, x, y, k) in points.items():
        if y < info["height"] * 0.5 or not all(f + i in points for i in (-back, -1, 1, back)):
            continue
        if y - points[f - back][2] < pace(10, fps) or y - points[f - 1][2] < pace(3, fps):
            continue
        if y - points[f + 1][2] < pace(1, fps) or y - points[f + back][2] < pace(3, fps):
            continue
        after = [points[j] for j in range(f + 1, f + nframes(14, fps) + 1) if j in points]
        if len(after) < nframes(6, fps) or any(np.hypot(x - a, y - b) > 40 for _, a, b, _ in after):
            continue
        if not result or f - result[-1][0] > nframes(15, fps):
            result.append([f, x, y])
    return result


def combine(info, pred, path):
    """Only use motion coordinates when both detectors agree, or as fallback.
    Track IDs are kept independent; never draw a line through unrelated points.
    """
    raw = pred["raw"]
    model = new_tracks(raw, info["cuts"], info["fps"])
    base = info["points"]
    classic = {p[0]: p for p in base}
    points = []
    evidence = []
    counts = {"agreement": 0, "model": 0, "motion": 0}
    refine(path, model, classic)
    group = -1
    last = None
    for f in sorted(model.keys() | classic.keys()):
        a, b = classic.get(f), model.get(f)
        if b:
            _, x, y, k, score = b
            same = a and np.hypot(x - a[1], y - a[2]) < 10
            if same:
                x, y = a[1:3]
            origin = "agreement" if same else "model"
        else:
            _, x, y, k = a
            score = None
            origin = "motion"
        # Preserve good OpenCV trajectories through brief neural dropouts and
        # keep real direction changes as independent flight segments.
        join = False
        if last is not None and f - last <= nframes(3, info["fps"]):
            if b and last in model and model[last][3] == b[3]:
                join = True
            elif a and last in classic and classic[last][3] == a[3] and not (b and last in model):
                join = origin != "model" and evidence[-1][1] != "model"
        if not join:
            group += 1
        points.append([f, x, y, group])
        evidence.append([f, origin, score])
        counts[origin] += 1
        last = f
    info.update(
        points=points,
        engine="tracknet",
        tracking={
            "model": "TrackNetV3",
            "seconds": pred["seconds"],
            "backend": pred.get("backend", "OpenCV CPU"),
            "input": [W, H],
            "counts": counts,
            "baseFrames": len(base),
            "modelFrames": len(model),
            "sources": evidence,
        },
        baseline=base,
    )
    info["bounces"] = bounce_candidates(info)
    return info
