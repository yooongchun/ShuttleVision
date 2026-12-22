"""TrackNetV3 ONNX inference on the same time base as vision.detect."""

import hashlib
import math
import os
import sys
import time
from ..core.inference import progress
from ..core import media, vision as v
from ..core.vision import cv, np, nframes, pace

MODEL = v.MODELS / "tracknet3_cpu.onnx"
DIGEST = "402e5bff413ec48538eef1d8bb9ef80458756bc6a81ec006ce6f5f8bd716e3eb"
W, H, N = 512, 288, 8
# InpaintNet (TrackNetV3 trajectory rectification) fills short detection dropouts.
INPAINT_MODEL = v.MODELS / "inpaintnet_cpu.onnx"
INPAINT_SHA = v.MODELS / "inpaintnet.sha256"
INPAINT_SCORE = 0.4
COOR_TH = 50.0 / math.sqrt(H * H + W * W)  # TrackNetV3 normalized "invisible" cutoff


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


def _read_images(cap, start, stop):
    """Decode absolute frames [start, stop) without decoding earlier frames."""
    if start > 0:
        cap.set(cv.CAP_PROP_POS_FRAMES, int(start))
    images = []
    for _ in range(int(stop) - int(start)):
        ok, frame = cap.read()
        if not ok:
            break
        images.append(rgb(frame))
    return images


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


def infer_ranges(path, height, report, ranges, on_result=None):
    """Run TrackNet on absolute frame ranges [start, stop) only.

    Ranges must start on the 8-frame grid so every window matches whole-video
    inference; ``stop`` is clamped to the available frame count. Returns one
    result dict per range: ``{raw, start, stop, seconds, backend}`` where
    ``raw[k]`` belongs to absolute frame ``start + k``.
    """
    ranges = [(int(a), int(b)) for a, b in ranges if int(b) > int(a)]
    if not ranges:
        return []
    started = time.monotonic()
    net = v.load_net(MODEL, DIGEST)
    # Background is a global, low-resolution reference. Decode selected windows from the master.
    if isinstance(path, media.Original):
        bg = background(path.proxy or path.path.with_name("video.mp4"))
    else:
        bg = background(path)
    old = cv.getNumThreads()
    buf = np.zeros((1, 32, H, W), np.float32)
    buf[0, :3] = bg / 255.0
    results = []
    total = sum(b - a for a, b in ranges)
    done = 0
    try:
        cv.setNumThreads(6)
        for start, stop in ranges:
            if start % N:
                raise ValueError("TrackNet 分段起点未对齐 8 帧")
            t0 = time.monotonic()
            raw = []
            with media.frames(path, start, stop) as frames:
                for f in range(start, stop, N):
                    take = min(N, stop - f)
                    for j in range(N):
                        if j < take:
                            image = rgb(next(frames)) / 255.0
                        buf[0, 3 + j * 3 : 6 + j * 3] = image
                    net.setInput(buf)
                    heat = net.forward()
                    if heat.shape != (1, N, H, W):
                        raise ValueError("TrackNet 热图维度异常")
                    raw.extend(peaks(h, height) for h in heat[0, :take])
                    done += take
                    if report and (done % 32 == 0 or f + take == stop):
                        report(5 + int(80 * done / total),
                               "TrackNetV3 · " + progress(net, started, done, total))
            result = dict(raw=raw, start=start, stop=stop,
                          seconds=round(time.monotonic() - t0, 2), backend=net.backend)
            results.append(result)
            if on_result:
                on_result(result)
    finally:
        cv.setNumThreads(old)
    return results


def _segments(n, cuts):
    """Maximal runs of non-cut frames as [start, stop) pairs."""
    blocked = {int(c) for c in cuts}
    segs = []
    lo = 0
    for f in range(n + 1):
        if f == n or f in blocked:
            if lo < f:
                segs.append((lo, f))
            lo = f + 1
    return segs


def _candidate_score(cand, height=720):
    """Unary score for a candidate: favour confident, mid-frame detections."""
    _, x, y, s = cand
    value = 4.0 * (s - 0.20) + 2.0 * max(0.0, s - 0.55)
    if s >= 0.42:
        value += 0.35
    # Candidates at the extreme border are usually partial cut-offs.
    if x < 2 or x > 1278 or y < 2 or y > height - 2:
        value -= 0.1
    return value


def _candidate_link(prev2, last, cand, fps):
    """Cost of linking two candidates.

    The link is refused when it exceeds the speed bound.  A smooth continuation
    uses constant-velocity prediction; a real hit may turn, but is charged a
    fixed impact cost so unrelated distant peaks cannot be joined cheaply.
    """
    lf, lx, ly, _ = last
    cf, cx, cy, _ = cand
    dt = cf - lf
    if dt <= 0 or dt > max(1, nframes(10, fps)):
        return None
    dist = math.hypot(cx - lx, cy - ly)
    step_limit = pace(195, fps)
    if dist > step_limit * dt * 1.12:
        return None
    if prev2 is not None:
        pf, px, py, _ = prev2
        span = lf - pf
        if span > 0:
            vx, vy = (lx - px) / span, (ly - py) / span
        else:
            vx = vy = 0.0
        speed = math.hypot(vx, vy)
        pred_x, pred_y = lx + vx * dt, ly + vy * dt
        innov = math.hypot(cx - pred_x, cy - pred_y)
        sigma = max(4.0, 4.0 + 0.17 * speed) * 30.0 / fps
        sigma *= 1.0 + 0.15 * (dt - 1)
        smooth = min(10.0, (innov / sigma) ** 1.3)
        # Abrupt direction/velocity changes are allowed at an explicit cost,
        # bounded by the innovation to avoid hopping to another court's ball.
        impact = 0.35 + 0.007 * innov * 30.0 / fps
        transition = min(smooth, impact)
        # Penalise a long stationary chain: moving-lit artefacts are not a ball.
        if dist < 1.2 * 30.0 / fps and speed < 1.5 * 30.0 / fps:
            transition += 0.24
    else:
        sigma = 7.0 * 30.0 / fps * (1.0 + 0.15 * (dt - 1))
        transition = min(14.0, (dist / sigma) ** 1.4)
    transition += 0.30 * (dt - 1)
    return transition


def _best_chain(raw, lo, hi, fps, height=720.0, beam_size=48):
    """Beam search for the most plausible multi-candidate path in [lo, hi)."""
    beams = []  # (score, last_candidate, prev2_candidate, node_index)
    nodes = []  # (candidate, parent_index)
    best_idx, best_score = None, -1e18
    max_dt = nframes(10, fps)
    for f in range(lo, hi):
        options = [o for o in raw[f] if o and o[0] >= 0.08]
        candidates = [
            (f, float(o[1]), float(o[2]), float(o[0])) for o in options[:3]
        ]
        candidates.sort(key=lambda c: -c[3])
        following = []
        # Keep existing candidates alive through missing frames.
        for score, last, prev2, idx in beams:
            if f - last[0] <= max_dt:
                following.append((score - 0.35, last, prev2, idx))
        # Allow a new track to start only from a reasonably confident detection.
        for cand in candidates:
            if cand[3] < 0.22:
                continue
            score = _candidate_score(cand, height) - 0.9
            nodes.append((cand, None))
            following.append((score, cand, None, len(nodes) - 1))
        # Extend every surviving beam with every candidate on this frame.
        for score, last, prev2, idx in beams:
            if f - last[0] > max_dt:
                continue
            for cand in candidates:
                cost = _candidate_link(prev2, last, cand, fps)
                if cost is None:
                    continue
                value = score + _candidate_score(cand, height) - cost
                nodes.append((cand, idx))
                following.append((value, cand, last, len(nodes) - 1))
        if not following:
            beams = []
            continue
        following.sort(key=lambda item: item[0], reverse=True)
        kept = []
        seen = set()
        for item in following:
            score, cand, prev2, idx = item
            key = (cand, prev2)
            if key in seen:
                continue
            seen.add(key)
            kept.append(item)
            if score > best_score:
                best_score, best_idx = score, idx
            if len(kept) >= beam_size:
                break
        beams = kept
    if best_idx is None:
        return []
    chain = []
    index = best_idx
    while index is not None:
        cand, index = nodes[index]
        chain.append(cand)
    chain.reverse()
    return chain


def _split_flight_groups(chain, fps):
    """Split a selected path into displayable flights at gaps and sharp turns."""
    groups = []
    current = []
    step = nframes(1, fps)
    for point in chain:
        f, x, y, _ = point
        if current:
            prev = current[-1]
            gap = f - prev[0]
            if gap > nframes(3, fps):
                groups.append(current)
                current = []
            elif len(current) > 1:
                prior = next((q for q in reversed(current[:-1]) if q[0] <= prev[0] - step), None)
                if prior is not None:
                    span = prev[0] - prior[0]
                    pvx = (prev[1] - prior[1]) / span
                    pvy = (prev[2] - prior[2]) / span
                    speed = math.hypot(pvx, pvy)
                    vx = (x - prev[1]) / gap
                    vy = (y - prev[2]) / gap
                    if math.hypot(vx - pvx, vy - pvy) > pace(max(12.0, 0.85 * speed), fps):
                        groups.append(current)
                        current = []
        current.append(point)
    if current:
        groups.append(current)
    return groups


def new_tracks(raw, cuts, fps):
    """Track the shuttle across multiple candidates instead of always taking max.

    Each 8-frame TrackNet window may return up to three peaks.  A beam search
    links them with a constant-velocity model, a confidence score and a dynamic
    speed bound, so a neighbouring court's stronger peak or a short low-score
    dropout does not break the current flight.  A second pass on uncovered
    intervals extracts quieter flights without allowing them to steal points from
    the strongest chain.  Output retains the legacy ``[frame, x, y, group, score]``
    shape so 3-D fitting and replay rendering stay compatible.
    """
    good = {}
    chains = []
    legacy = {}
    height = max([o[2] for frame in raw for o in frame if o] or [720.0])
    pending = _segments(len(raw), cuts)
    while pending:
        lo, hi = pending.pop(0)
        if lo >= hi or not any(raw[f] for f in range(lo, hi)):
            continue
        chain = _best_chain(raw, lo, hi, fps, height)
        if not chain:
            continue
        xs = [p[1] for p in chain]
        ys = [p[2] for p in chain]
        span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
        if len(chain) < nframes(3, fps) or span < 18:
            # Preserve the legacy behaviour on very short snippets rather than
            # repeatedly extracting one noisy candidate.
            for f, row in _legacy_tracks(raw, lo, hi, fps).items():
                legacy.setdefault(f, row)
            continue
        chains.append(chain)
        first, last = chain[0][0], chain[-1][0]
        if first > lo:
            pending.insert(0, (lo, first))
        if last + 1 < hi:
            pending.insert(0, (last + 1, hi))

    gid = 0
    for chain in sorted(chains, key=lambda c: c[0][0]):
        for group in _split_flight_groups(chain, fps):
            count = len(group)
            mean_score = sum(p[3] for p in group) / count
            xs = [p[1] for p in group]
            ys = [p[2] for p in group]
            span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
            frames = [p[0] for p in group]
            travel = sum(
                math.hypot(group[i][1] - group[i - 1][1], group[i][2] - group[i - 1][2])
                for i in range(1, count)
            )
            speed = travel / max(1.0, (frames[-1] - frames[0]) / fps)
            # Keep short boundary fragments produced at sharp impacts; the whole
            # chain has already passed the minimum-length check above.
            if span < 18 or mean_score < 0.24:
                continue
            # A long, slow, low-confidence line is a static background artefact
            # (advertising board, curtain fold, net post), not a flying ball.
            if speed < 9.0 and mean_score < 0.62:
                continue
            if mean_score < 0.42 and (count < nframes(8, fps) or span < 35):
                continue
            gid += 1
            for f, x, y, score in group:
                good[f] = [f, x, y, gid, score]
    # Fallback tracks receive unique groups after the main chains so a coincident
    # numeric id can never join unrelated flights.
    legacy_groups = {}
    for f in sorted(legacy):
        row = legacy[f]
        key = (row[3],)
        if key not in legacy_groups:
            gid += 1
            legacy_groups[key] = gid
        good.setdefault(f, [f, row[1], row[2], legacy_groups[key], row[4]])
    return good


def _legacy_tracks(raw, lo, hi, fps):
    """Original strongest-first tracker, used only for very short residues."""
    step = nframes(1, fps)
    runs = []
    run = []
    for f in range(lo, hi):
        if not raw[f]:
            continue
        score, x, y = raw[f][0]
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


def inpaint_net():
    """Load the InpaintNet ONNX via ONNX Runtime.

    The graph is built from Conv1d layers, which OpenCV DNN does not import, so
    this deliberately avoids ``load_net`` and its OpenCV fallback. Returns a
    callable ``seq -> rectified`` or ``None`` when the model is missing or fails
    its integrity check.
    """
    if not INPAINT_MODEL.is_file():
        return None
    if INPAINT_SHA.is_file():
        expected = INPAINT_SHA.read_text(encoding="ascii").strip().split()[0]
        if hashlib.sha256(INPAINT_MODEL.read_bytes()).hexdigest() != expected:
            print("InpaintNet 权重校验失败，已跳过轨迹补全", file=sys.stderr)
            return None
    try:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(4, os.cpu_count() or 2)
        session = ort.InferenceSession(
            str(INPAINT_MODEL), opts, providers=["CPUExecutionProvider"]
        )
        key = session.get_inputs()[0].name
        return lambda x: session.run(None, {key: x})[0]
    except Exception as exc:
        print(f"InpaintNet 不可用，已跳过轨迹补全: {exc}", file=sys.stderr)
        return None


def _inpaint_mask(y, vis, th_h, max_gap=None):
    """Mark disappearance runs that reappear in-frame (TrackNetV3 mask logic).

    ``max_gap`` caps the length of a recoverable dropout, so a shuttle that is
    gone for a long stretch (out of the camera, between plays) is never bridged.
    """
    n = len(vis)
    mask = np.zeros(n, np.float32)
    i = j = 0
    while j < n:
        while i < n - 1 and vis[i] == 1:
            i += 1
        j = i
        while j < n - 1 and vis[j] == 0:
            j += 1
        if j == i:
            break
        if max_gap is not None and j - i > max_gap:
            i = j
            continue
        if i == 0 and y[j] > th_h:
            mask[:j] = 1
        elif i > 1 and y[i - 1] > th_h and y[j] > th_h:
            mask[i:j] = 1
        i = j
    return mask


def rectify(raw, height, fps, cuts=()):
    """Fill short TrackNet dropouts with InpaintNet and return the augmented raw.

    Frames whose best peak falls below the acceptance score (0.25) count as
    invisible. Gaps that reappear in-frame are rectified by InpaintNet and
    re-inserted as synthetic peaks so ``new_tracks`` can bridge them. Returns
    ``(raw, filled)``; the input list is left untouched and ``filled`` is 0 when
    InpaintNet is unavailable or nothing needs filling.
    """
    run = inpaint_net()
    if run is None:
        return raw, 0
    n = len(raw)
    coords = np.zeros((n, 2), np.float32)
    vis = np.zeros(n, np.int8)
    for f, options in enumerate(raw):
        if options and options[0][0] >= 0.25:
            coords[f] = options[0][1:3]
            vis[f] = 1
    th_h = height * 0.05
    max_gap = nframes(12, fps)
    mask = np.zeros(n, np.float32)
    for lo, hi in _segments(n, cuts):
        mask[lo:hi] = _inpaint_mask(coords[lo:hi, 1], vis[lo:hi], th_h, max_gap)
    if not mask.any():
        return raw, 0
    scale = np.array([1280.0, float(height)], np.float32)
    seq = np.empty((1, 3, n), np.float32)
    seq[0, 0] = coords[:, 0] / scale[0]
    seq[0, 1] = coords[:, 1] / scale[1]
    seq[0, 2] = mask
    try:
        out = run(seq)  # (1, 2, n), sigmoid-normalized
    except Exception as exc:
        print(f"InpaintNet 推理失败，已跳过轨迹补全: {exc}", file=sys.stderr)
        return raw, 0
    rect = np.stack([out[0, 0], out[0, 1]], axis=1)
    rect = rect * mask[:, None] + coords / scale * (1.0 - mask[:, None])
    rect[(rect[:, 0] < COOR_TH) & (rect[:, 1] < COOR_TH)] = 0.0
    rect *= scale
    filled = 0
    result = list(raw)
    for f in range(n):
        if mask[f] and not vis[f] and rect[f, 0] > 0 and rect[f, 1] > 0:
            peak = [INPAINT_SCORE, round(float(rect[f, 0]), 1), round(float(rect[f, 1]), 1)]
            result[f] = [peak, *result[f]]
            filled += 1
    return result, filled


def _refine_at(cap, scale, model, classic, f):
    if f not in model or f in classic:
        return
    ok, bgr = cap.retrieve()
    if not ok:
        return
    _refine_image(bgr, scale, model, f)


def _refine_image(bgr, scale, model, f):
    _, x, y, k, s = model[f]
    left = max(0, round((x - 43) * scale))
    top = max(0, round((y - 26) * scale))
    crop = bgr[top : round((y + 26) * scale), left : round((x + 43) * scale)]
    if crop.size == 0:
        return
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
            _refine_at(cap, scale, model, classic, f)
    finally:
        cap.release()


def refine_frames(path, model, classic, frames=None):
    """Refine only model frames in the requested absolute frame range.

    Seeks per contiguous run of model frames and verifies the decoded frame
    number against its requested absolute index; a container whose seek is
    approximate falls back to exact decoding from an earlier keyframe only for
    the affected runs.
    """
    wanted = sorted(
        f for f in set(int(x) for x in (model if frames is None else frames))
        if f in model and f not in classic
    )
    if not wanted:
        return
    if isinstance(path, media.Original):
        # Group nearby corrections so a 4K decoder is not opened for every missed point.
        runs = []
        for f in wanted:
            if not runs or f - runs[-1][1] > path.fps:
                runs.append([f, f])
            else:
                runs[-1][1] = f
        for lo, hi in runs:
            with media.frames(path, lo, hi + 1) as stream:
                for f, frame in enumerate(stream, lo):
                    if f in model and f not in classic:
                        _refine_image(frame, path.width / 1280, model, f)
        return
    cap = v.capture(path)
    scale = cap.get(cv.CAP_PROP_FRAME_WIDTH) / 1280
    limit = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    try:
        runs = []
        for f in wanted:
            if runs and f == runs[-1][1] + 1:
                runs[-1] = (runs[-1][0], f)
            else:
                runs.append((f, f))
        for lo, hi in runs:
            if lo >= limit:
                break
            cap.set(cv.CAP_PROP_POS_FRAMES, lo)
            at = int(round(cap.get(cv.CAP_PROP_POS_FRAMES)))
            if at > lo:
                # Overshoot after an inexact seek: restart a little earlier and
                # grab forward so every frame stays aligned to its absolute index.
                origin = max(0, lo - 24)
                cap.set(cv.CAP_PROP_POS_FRAMES, origin)
                at = int(round(cap.get(cv.CAP_PROP_POS_FRAMES)))
                if at > lo:
                    continue
            f = max(0, at)
            while f <= hi:
                if not cap.grab():
                    break
                if f >= lo:
                    _refine_at(cap, scale, model, classic, f)
                f += 1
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

    ``pred`` may include ``start``, the absolute frame number of ``pred['raw'][0]``.
    In that case cuts are aligned to the local raw timeline, track frames are
    shifted back to absolute numbers and refinement seeks only to model frames
    instead of scanning from frame zero. Without ``start`` the behaviour is
    unchanged from whole-match inference.
    """
    raw = pred["raw"]
    offset = int(pred.get("start", 0))
    base = list(info["points"])
    cuts = info["cuts"]
    if offset:
        local_cuts = sorted(c - offset for c in cuts if offset <= c < offset + len(raw))
    else:
        local_cuts = cuts
    raw, inpainted = rectify(raw, info["height"], info["fps"], local_cuts)
    tracks = new_tracks(raw, local_cuts, info["fps"])
    if offset:
        model = {f + offset: [f + offset, *row[1:]] for f, row in tracks.items()}
    else:
        model = tracks
    classic = {p[0]: p for p in base}
    if offset or pred.get("selected_frames") is not None:
        # Selected-rally path: refine only model frames in the inferred window.
        refine_frames(path, model, classic, pred.get("selected_frames"))
    else:
        refine(path, model, classic)
    points = []
    evidence = []
    counts = {"agreement": 0, "model": 0, "motion": 0}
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
            "inpainted": inpainted,
            "sources": evidence,
        },
        baseline=base,
    )
    info["bounces"] = bounce_candidates(info)
    return info
