"""Single-court singles pose tracking. Coordinates refer to the 1280-wide replay."""

import math
import time
from inference import progress
import vision as v
from vision import BASE_FPS, cv, np, nframes, pace

MODEL = v.MODELS / "yolov8n-pose/model.onnx"
SHA = "04f6d2416266f2aba6c5ba8b26de33ed9eba3279f972ac02e33f9f1366547586"


def detect(net, frame):
    h, w = frame.shape[:2]
    scale = 640 / max(h, w)
    sw, sh = round(w * scale), round(h * scale)
    ox, oy = (640 - sw) // 2, (640 - sh) // 2
    pad = np.full((640, 640, 3), 114, np.uint8)
    pad[oy : oy + sh, ox : ox + sw] = cv.resize(frame, (sw, sh))
    net.setInput(cv.dnn.blobFromImage(pad, 1 / 255, swapRB=True))
    pred = net.forward()[0].T
    rows = pred[(pred[:, 4] > 0.22) & (pred[:, 3] > sh * 0.115)]
    if not len(rows):
        return []
    boxes = rows[:, :4].copy()
    boxes[:, :2] -= boxes[:, 2:] * 0.5
    kept = cv.dnn.NMSBoxes(boxes.tolist(), rows[:, 4].tolist(), 0.22, 0.48)
    result = []
    for i in np.ravel(kept)[:12]:
        row = rows[i]
        box = boxes[i]
        box[:2] -= [ox, oy]
        box *= 1280 / sw
        joints = row[5:].reshape(17, 3).astype(float)
        joints[:, :2] = (joints[:, :2] - [ox, oy]) * (1280 / sw)
        if np.mean(joints[[5, 6, 11, 12], 2]) < 0.32:
            continue
        # Sample shirt colour inside the shoulder/hip polygon, not the whole box.
        torso = (joints[[5, 6, 12, 11], :2] * (w / 1280)).astype(np.int32)
        center = torso.mean(axis=0)
        region = np.zeros((h, w), np.uint8)
        cv.fillConvexPoly(region, ((torso + center) * 0.5).astype(np.int32), 255)
        colour = list(cv.mean(frame, mask=region)[:3])
        result.append(
            [
                round(float(row[4]), 3),
                np.round(box.astype(float), 1).tolist(),
                joints.round(2).tolist(),
                [round(c, 1) for c in colour],
            ]
        )
    return result


def far_region(info):
    H, z = v.geometry(info["corners"], info["height"])
    corners = []
    for x in (-3.35, 3.35):
        for y in (0, 7.1):
            for height in (0, 2.45):
                a = H @ [x, y, 1] + z * height
                if a[2] > 0.05:
                    corners.append(a[:2] / a[2])
    if not corners:
        return None
    x, y = np.min(corners, axis=0)
    u, w = np.max(corners, axis=0)
    if info.get("doubles"):
        # Reuse a generous crop for both far-side athletes, including lateral lunges.
        return [
            max(0, int(x - 90)),
            max(0, int(y - 70)),
            min(1280, int(u + 90)),
            min(int(info["height"]), int(w + 55)),
        ]
    return [
        max(0, int(x - 45)),
        max(0, int(y - 35)),
        min(1280, int(u + 45)),
        min(int(info["height"]), int(w + 40)),
    ]


def zoom_detect(net, frame, region):
    if not region:
        return []
    s = frame.shape[1] / 1280
    left, top, right, bottom = [round(t * s) for t in region]
    if right - left < 60 or bottom - top < 60 or right - left > frame.shape[1] * 0.94:
        return []
    zoom = frame[top:bottom, left:right]
    scale = zoom.shape[1] / frame.shape[1]
    offset = np.array([left / s, top / s])
    result = []
    for score, box, points, colour in detect(net, zoom):
        box = np.array(box) * scale
        box[:2] += offset
        if box[3] < 60:
            continue
        j = np.array(points)
        j[:, :2] = j[:, :2] * scale + offset
        result.append([score, box.round(1).tolist(), j.round(2).tolist(), colour])
    return result


def infer(path, report, region=None, zoom_only=False, *, fps):
    net = v.load_net(MODEL, SHA)
    cap = v.capture(path)
    n = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    old = cv.getNumThreads()
    start = time.monotonic()
    out = []
    try:
        cv.setNumThreads(4)
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            people = [] if zoom_only else detect(net, frame)
            out.append(people + zoom_detect(net, frame, region))
            if len(out) % nframes(24, fps) == 0:
                report(
                    3 + int(83 * len(out) / max(n, 1)),
                    "姿态 · " + progress(net, start, len(out), n),
                )
    finally:
        cap.release()
        cv.setNumThreads(old)
    if not out or len(out) != n:
        raise ValueError("回放副本解码不完整")
    return dict(frames=out, seconds=round(time.monotonic() - start, 2), backend=net.backend)


def infer_range(path, report, region, start, stop, *, fps, net=None):
    """Infer only absolute frames [start, stop) from the replay.

    Seeks directly to ``start`` rather than decoding the whole match. Each
    returned frame index corresponds to absolute frame ``start + k``.
    """
    if net is None:
        net = v.load_net(MODEL, SHA)
    cap = v.capture(path)
    old = cv.getNumThreads()
    began = time.monotonic()
    out = []
    total = max(1, int(stop) - int(start))
    limit = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    total = min(total, max(0, limit - int(start)))
    if total <= 0:
        cap.release()
        cv.setNumThreads(old)
        raise ValueError("姿态分段超出视频范围")
    try:
        cv.setNumThreads(4)
        at = 0
        if start > 0:
            cap.set(cv.CAP_PROP_POS_FRAMES, int(start))
            at = int(round(cap.get(cv.CAP_PROP_POS_FRAMES)))
            if at > int(start):
                raise ValueError("回放定位不准确")
        while at < int(start) and cap.grab():
            at += 1
        while len(out) < total:
            ok, frame = cap.read()
            if not ok:
                break
            people = detect(net, frame)
            out.append(people + zoom_detect(net, frame, region))
            if len(out) % nframes(24, fps) == 0 or len(out) == total:
                report(
                    3 + int(83 * len(out) / total),
                    "姿态 · " + progress(net, began, len(out), total),
                )
    finally:
        cap.release()
        cv.setNumThreads(old)
    if len(out) != total:
        raise ValueError("姿态分段读取不完整")
    real_stop = int(start) + total
    return dict(
        frames=out,
        start=int(start),
        stop=real_stop,
        seconds=round(time.monotonic() - began, 2),
        backend=net.backend,
    )


def project(H, z, x, y, h=0):
    p = H @ [x, y, 1] + h * z
    return p[:2] / p[2]


def candidates(info, people, H, z):
    for q, (bx, by, bw, bh), points, *extra in people:
        j = np.array(points)
        ankles = j[15:17]
        visible = ankles[:, 2] > 0.28
        if not visible.any() or q < 0.32:
            continue
        feet = ankles[visible, :2].mean(axis=0)
        feet[1] += bh * 0.05
        if not 0 < feet[1] < info["height"] + 12:
            continue
        x, y = v.on_floor(H, *feet)
        if not np.isfinite(x + y) or abs(x) > 3.95 or abs(y) > 7.8:
            continue
        unit = np.linalg.norm(project(H, z, x, y, 1) - feet)
        if not 0.74 < bh / max(unit, 1) < 2.65:
            continue
        torso = j[[5, 6, 11, 12], :2].mean(axis=0)
        # Remove crops cut through the player, and bystanders beyond the baseline.
        if abs(torso[0] - feet[0]) > unit * 1.12:
            continue
        rank = (
            q
            + 0.18 * float(j[5:, 2].mean())
            - 0.23 * max(0, abs(y) - 6.7)
            - 0.20 * max(0, abs(x) - 2.75)
        )
        yield rank, np.array([x, y]), j, torso, unit, np.array(extra[0], float) if extra else None


def associate(info, frames, H, z, offset=0):
    from scipy.optimize import linear_sum_assignment

    fps = info["fps"]
    count = 4 if info.get("doubles") else 2
    tracks = [{} for _ in range(count)]
    cuts = set(info["cuts"])
    memory = {}
    colours = {}
    for index, people in enumerate(frames):
        f = index + offset
        if f in cuts:
            memory.clear()
            continue
        options = []
        for item in sorted(candidates(info, people, H, z), key=lambda q: -q[0]):
            rank, xy, j, torso, unit, colour = item
            if any(np.linalg.norm(torso - t[3]) < 0.42 * max(t[4], unit) for t in options):
                continue
            options.append(item)
        costs = np.full((count, len(options) + count), 0.94)
        for slot in range(count):
            prior = memory.get(slot)
            sign = 1 if slot % 2 else -1
            for k, (rank, xy, j, torso, unit, colour) in enumerate(options):
                if xy[1] * sign < -0.12:
                    continue
                cost = 1.22 - rank
                if prior and f - prior[0] < nframes(18, fps):
                    dt = f - prior[0]
                    ahead = min(dt, nframes(3, fps))
                    move = np.linalg.norm(torso - prior[1] - prior[3] * ahead) / unit
                    if move > 0.58 + pace(0.18, fps) * dt:
                        continue
                    cost += 0.45 * move + pace(0.09, fps) * np.linalg.norm(xy - prior[2]) - 0.15
                if count == 4 and slot in colours and colour is not None:
                    diff = colour - colours[slot]
                    cost += min(1.6, np.linalg.norm(diff) / 235 + np.std(diff) / 35)
                    other = colours.get(slot ^ 2)
                    if other is not None:
                        delta = other - colours[slot]
                        chroma = delta - delta.mean()
                        if np.linalg.norm(chroma) > 12 and np.dot(diff, chroma) > 0.72 * (
                            chroma @ chroma
                        ):
                            cost += 0.6
                if count == 4 and slot not in colours:
                    cost += 0.025 * xy[0] * (1 if slot < 2 else -1)
                costs[slot, k] = cost
        for slot, k in zip(*linear_sum_assignment(costs)):
            if k >= len(options) or costs[slot, k] >= 0.94:
                continue
            rank, xy, j, torso, unit, colour = options[k]
            prev = memory.get(slot)
            vel = (
                (torso - prev[1]) * 0.55 + prev[3] * 0.45
                if prev and prev[0] == f - 1
                else np.zeros(2)
            )
            tracks[slot][f] = [xy, j, False]
            memory[slot] = (f, torso, xy, vel)
            if colour is not None and rank > 0.78:
                colours[slot] = (
                    colour if slot not in colours else 0.97 * colours[slot] + 0.03 * colour
                )
    return tracks


def smooth(track, cuts, fps):
    from scipy.ndimage import gaussian_filter1d, median_filter

    keys = sorted(track)
    for a, b in zip(keys, keys[1:]):
        if b - a > nframes(8, fps) or any(i in cuts for i in range(a, b + 1)):
            continue
        x, p, _ = track[a]
        y, q, _ = track[b]
        if np.linalg.norm(x - y) > 2.1:
            continue
        for i in range(a + 1, b):
            t = (i - a) / (b - a)
            j = p * (1 - t) + q * t
            j[:, 2] = np.minimum(p[:, 2], q[:, 2])
            track[i] = [x * (1 - t) + y * t, j, True]
    keys = sorted(track)
    for group in np.split(keys, np.flatnonzero(np.diff(keys) > 1) + 1):
        if len(group) < nframes(3, fps):
            for i in group:
                del track[i]
            continue
        xy = np.array([track[i][0] for i in group])
        p = np.array([track[i][1] for i in group])
        # Foot projection is unstable during jumps; smooth independently of fast wrists.
        # The filters keep their duration in seconds, so widen them with the frame rate.
        xy = gaussian_filter1d(
            median_filter(xy, size=(2 * nframes(2, fps) + 1, 1)),
            2.1 * fps / BASE_FPS,
            axis=0,
            mode="nearest",
        )
        for k in range(17):
            weight = np.clip((p[:, k, 2] - 0.15) * 3, 0, 1)
            sigma = (0.65 if k in (7, 8, 9, 10) else 1.1) * fps / BASE_FPS
            denom = gaussian_filter1d(weight, sigma)
            filt = gaussian_filter1d(p[:, k, :2] * weight[:, None], sigma, axis=0)
            ok = denom > 0.05
            p[ok, k, :2] = filt[ok] / denom[ok, None]
        for i, x, j in zip(group, xy, p):
            track[i][:2] = [x, j]


def lift(H, z, camera, xy, j, side):
    """Ray intersection with a vertical plane through the player's ground position.
    Resolve foreshortened limbs with anatomical length priors toward the net.
    This is a visualization rig, not measured depth or an action classifier.
    """
    front = xy - camera[:2]
    front = front / max(1e-6, np.linalg.norm(front))
    across = np.array([front[1], -front[0]])
    origin = H @ [*xy, 1]
    basis = np.column_stack((H[:, :2] @ across, z, origin))
    uv = cv.perspectiveTransform(j[None, :, :2].copy(), np.linalg.inv(basis))[0]
    # Keep depth offsets small so the projected body stays close to the observation.
    pts = np.column_stack((xy + uv[:, :1] * across, np.clip(uv[:, 1], 0.04, 2.65)))
    sign = 1 if side == 0 else -1
    for i in (5, 6, 11, 12):
        pts[i, 1] += sign * 0.04
    for i in (5, 6):
        if j[i, 2] < 0.22:
            continue
        for parent, child, length in [(i, i + 2, 0.32), (i + 2, i + 4, 0.29)]:
            diff = pts[child] - pts[parent]
            dist = np.linalg.norm(diff)
            if dist > length * 1.26:
                pts[child] = pts[parent] + diff * (length * 1.26 / dist)
            else:
                pts[child, :2] += front * sign * min(0.21, math.sqrt(max(0, length**2 - dist**2)))
    for i in (15, 16):
        pts[i, 2] = max(0.05, min(0.38, pts[i, 2]))
    return pts


def contacts(info, tracks):
    """Require a change of shuttle velocity and a reachable player wrist."""
    fps = info["fps"]
    pts = info["points"]
    events = []
    cuts = set(info["cuts"])
    lands = [r["land"][0] for r in info["rallies"] if r["land"]]
    around = nframes(2, fps)
    for i in range(around, len(pts) - around):
        f, x, y, k = pts[i]
        g, u, w, n = pts[i + 1]
        if k == n or g - f > nframes(6, fps) or pts[i - around][3] != k or pts[i + around][3] != n:
            continue
        if any(t in cuts for t in range(f, g + 1)) or any(
            abs(t - f) < nframes(5, fps) for t in lands
        ):
            continue
        before = np.array([x, y]) - pts[i - around][1:3]
        after = np.array(pts[i + around][1:3]) - [u, w]
        cos = before @ after / max(1, np.linalg.norm(before) * np.linalg.norm(after))
        sound = any(abs(t * fps - f) < nframes(6, fps) for t in info["audio"])
        if cos > 0.35 and not (sound and cos < 0.8):
            continue
        if math.hypot(x - u, y - w) > pace(190 if sound else 145, fps) * (g - f):
            continue
        # The vertex can lie on either side of the frame boundary.
        best = None
        for frame, ball in [(f, [x, y]), (g, [u, w])]:
            for side, track in enumerate(tracks):
                if frame not in track:
                    continue
                xy, j, filled = track[frame]
                scale = np.linalg.norm(j[[5, 6], :2].mean(0) - j[[15, 16], :2].mean(0)) / 1.32
                if scale < 25:
                    continue
                for hand in (9, 10):
                    if j[hand, 2] < 0.26 or j[hand - 2, 2] < 0.22:
                        continue
                    delta = ball - j[hand, :2]
                    d = np.linalg.norm(delta) / scale
                    if d > 0.98:
                        continue
                    arm = j[hand, :2] - j[hand - 2, :2]
                    alignment = delta @ arm / max(1, np.linalg.norm(delta) * np.linalg.norm(arm))
                    cost = abs(d - 0.51) - 0.22 * alignment + 0.13 * filled - 0.09 * j[hand, 2]
                    if best is None or cost < best[0]:
                        best = (cost, frame, side, hand)
        if best is not None:
            cost, frame, side, hand = best
            if events and frame - events[-1][0] < nframes(8, fps):
                continue
            events.append([frame, side, hand])
    return events


def contact_targets(events, tracks, info, H, z, camera):
    # Intersect the shuttle ray with a plane slightly in front of the player.
    # Preserve the original estimates in analysis.json; only adjust the replay rig.
    balls = {p[0]: p[1:3] for p in info["points"]}
    result = []
    for frame, side, hand in events:
        row = tracks[side].get(frame)
        if not row or frame not in balls:
            continue
        wrist = np.array(row[5][hand])
        direction = 1 if side % 2 == 0 else -1
        origin = wrist[:2] + [0, 0.3 * direction]
        front = origin - camera[:2]
        across = np.array([front[1], -front[0]]) / max(1e-6, np.linalg.norm(front))
        B = np.column_stack((H[:, :2] @ across, z, H @ [*origin, 1]))
        a, b, c = np.linalg.solve(B, [*balls[frame], 1])
        if abs(c) < 1e-6:
            continue
        target = np.r_[origin + across * (a / c), b / c]
        d = target - wrist
        dist = np.linalg.norm(d)
        if dist < 0.08 or dist > 1.35:
            continue
        tip = wrist + d * (0.62 / dist)
        result.append([frame, side, hand, *tip.round(3).tolist()])
    return result


def flight_rig(info, targets, camera):
    # Adjust depth along the existing observation ray near inferred contacts.
    # Taper corrections inside each flight; no new positions over unobserved gaps.
    fps = info["fps"]
    original = {i: np.array(q) for i, *q in info["xyz"]}
    groups = {}
    result = {}
    for f, x, y, k in info["points"]:
        if f in original:
            groups.setdefault(k, []).append(f)
    events = {f: np.array(pt) for f, _, _, *pt in targets}
    for seq in groups.values():
        first, last = seq[0], seq[-1]
        anchors = []
        for boundary in [first, last]:
            contact = min(events, key=lambda i: abs(i - boundary), default=None)
            if contact is not None and abs(contact - boundary) <= nframes(2, fps):
                ray = original[boundary] - camera
                ratio = np.dot(events[contact] - camera, ray) / max(1e-6, ray @ ray)
                anchors.append((boundary, ratio))
        for f in seq:
            if not anchors:
                continue
            if len(anchors) == 2:
                t = (f - first) / max(1, last - first)
                ratio = anchors[0][1] * (1 - t) + anchors[1][1] * t
            else:
                edge, scale = anchors[0]
                ratio = 1 + (scale - 1) * max(0, 1 - abs(f - edge) / nframes(12, fps))
            q = camera + (original[f] - camera) * ratio
            if q[2] > 0.02:
                result[f] = q
    result.update(events)
    return [[int(f), *q.round(3).tolist()] for f, q in sorted(result.items())]


def build(info, raw, report):
    H, z = v.geometry(info["corners"], info["height"])
    camera = -np.linalg.solve(np.column_stack((H[:, :2], z)), H[:, 2])
    report(87, "剔除场外目标 · 关联近场与远场")
    import camera as cam

    mats = cam.matrices(info)

    offset = int(raw.get("start", 0))

    def detections():
        for index, people in enumerate(raw["frames"]):
            f = index + offset
            if mats is None:
                yield people
                continue
            norm = []
            for score, box, body, *more in people:
                j = np.array(body)
                j[:, :2] = cam.unwarp(mats, f, j[:, :2])
                scale = np.linalg.norm(mats[f, 0, :2])
                norm.append([score, np.array(box) / scale, j, *more])
            yield norm

    tracks = associate(info, detections(), H, z, offset=offset)
    info = cam.stable(info)
    cuts = set(info["cuts"])
    for track in tracks:
        smooth(track, cuts, info["fps"])
    if not any(tracks):
        raise ValueError("场内未检测到运动员，请检查标定与机位")
    events = contacts(info, tracks)
    result = []
    for side, track in enumerate(tracks):
        report(91 + side * 2, f"估计三维关节 · {side + 1}/{len(tracks)}")
        rows = []
        for i in sorted(track):
            xy, j, filled = track[i]
            body = lift(H, z, camera, xy, j, side % 2)
            if mats is not None:
                j = j.copy()
                j[:, :2] = j[:, :2] @ mats[i, :, :2].T + mats[i, :, 2]
            rows.append(
                [
                    int(i),
                    *xy.round(3).tolist(),
                    int(filled),
                    j.round(2).tolist(),
                    body.round(3).tolist(),
                ]
            )
        result.append(rows)
    by_frame = [{r[0]: r for r in rows} for rows in result]
    targets = contact_targets(events, by_frame, info, H, z, camera)
    return dict(
        model="YOLOv8n-pose",
        backend=raw.get("backend", "OpenCV CPU"),
        doubles=bool(info.get("doubles")),
        camera=info.get("camera", []),
        seconds=round(raw["seconds"], 2),
        corners=info["corners"],
        tracks=result,
        events=targets,
        rig=flight_rig(info, targets, camera),
    )
