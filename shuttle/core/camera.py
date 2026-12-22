"""Court proposals and camera motion compensation in normalized replay pixels."""

import numpy as np
from . import vision as v
from .vision import cv


def propose(frame):
    # Find contrasting painted lines. Only accept a symmetric, full-court view
    # when both short service lines and both back tramlines support the projection.
    h, w = frame.shape[:2]
    frame = cv.resize(frame, (1280, round(h * 1280 / w)))
    h = len(frame)
    gray = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
    bright = cv.subtract(gray, cv.blur(gray, (21, 21)))
    mask = np.uint8((bright > 23) & (gray > 120)) * 255
    mask[: h // 4] = 0
    lines = cv.HoughLinesP(mask, 1, np.pi / 720, 55, minLineLength=110, maxLineGap=24)
    if lines is None:
        return None
    groups = [[], [], []]
    for x, y, u, z in sorted(
        lines.reshape(-1, 4).astype(float), key=lambda a: -np.linalg.norm(a[2:] - a[:2])
    ):
        if abs(u - x) > 6 * abs(z - y):
            k = (z - y) / (u - x)
            b = y - k * x
            idx = 0
            key = k * 640 + b
        elif abs(z - y) > 45:
            k = (u - x) / (z - y)
            b = x - k * y
            key = k * h + b
            idx = 1 if k < -0.05 else 2
            if abs(k) > 3.2 or (idx == 1 and key > 600) or (idx == 2 and key < 680):
                continue
        else:
            continue
        if len(groups[idx]) < 14 and all(abs(key - t[0]) > 7 for t in groups[idx]):
            groups[idx].append((key, k, b))

    def cross(horiz, vert):
        _, a, b = horiz
        _, c, d = vert
        y = (a * d + b) / (1 - a * c)
        return [c * y + d, y]

    wide = cv.dilate(mask, np.ones((7, 7), np.uint8))
    best = 0.47
    answer = None
    coords = [
        [[x, y] for x in np.linspace(-3, 3, 45)] for y in (5.94, 1.98, -1.98, -5.94, 6.7, -6.7)
    ]
    coords += [[[x, y] for y in np.linspace(-6.7, 6.7, 45)] for x in (-3.05, -2.59, 2.59, 3.05)]
    coords = np.float32(coords).reshape(1, -1, 2)
    for far in groups[0]:
        for near in groups[0]:
            if near[0] - far[0] < 0.2 * h or near[0] < 0.64 * h:
                continue
            for left in groups[1][:8]:
                for right in groups[2][:8]:
                    quad = np.float32(
                        [cross(far, left), cross(far, right), cross(near, right), cross(near, left)]
                    )
                    if (
                        quad[1, 0] - quad[0, 0] < 260
                        or quad[2, 0] - quad[3, 0] < 570
                        or not cv.isContourConvex(quad)
                        or not (quad[0, 0] < 535 and quad[1, 0] > 735)
                        or quad[2, 0] - quad[1, 0] < 150
                        or quad[0, 0] - quad[3, 0] < 150
                        or far[0] < 0.4 * h
                    ):
                        continue
                    H = cv.getPerspectiveTransform(np.float32(v.COURT), quad)
                    xy = cv.perspectiveTransform(coords, H)[0].round().astype(int)
                    x, y = xy.T
                    inside = (x >= 0) & (x < 1280) & (y >= 0) & (y < h)
                    hit = np.zeros(len(x))
                    hit[inside] = wide[y[inside], x[inside]] / 255
                    strength = hit.reshape(-1, 45).mean(axis=1)
                    score = strength.mean()
                    if score > best and min(strength[:4]) > 0.22 and min(strength[6:]) > 0.24:
                        best = score
                        answer = {
                            "corners": quad.round(2).tolist(),
                            "support": round(float(score), 3),
                        }
    return answer


def follow(path, info, reference=0, step=10):
    """Estimate reference-to-image transforms against a fixed anchor, not chained flow."""
    cap = v.capture(path)
    n = int(cap.get(7))
    det = cv.SIFT_create(nfeatures=1600, contrastThreshold=0.022)

    def features(frame):
        g = cv.cvtColor(frame, cv.COLOR_BGR2GRAY)
        h, w = g.shape
        if w != 1280:
            # Features and masks are defined on the 1280-wide analysis view.
            g = cv.resize(g, (1280, round(h * 1280 / w)), interpolation=cv.INTER_AREA)
            h, w = g.shape
        mask = np.zeros_like(g)
        mask[: int(h * 0.52)] = 255
        mask[:, : int(w * 0.29)] = 255
        mask[:, int(w * 0.72) :] = 255
        mask[:48, :150] = 0
        k, d = det.detectAndCompute(g, mask)
        return np.float32([p.pt for p in k]) * 1280 / w, d

    try:
        cap.set(1, reference)
        ok, first = cap.read()
        if not ok:
            return []
        root, desc = features(first)
        if desc is None:
            return []
        matcher = cv.BFMatcher()
        anchors = []
        cap.set(1, 0)
        for i in range(n):
            if not cap.grab():
                break
            if i % step and i != n - 1:
                continue
            ok, b = cap.retrieve()
            if not ok:
                continue
            pts, d = features(b)
            if d is None or len(d) < 2:
                continue
            pairs = [
                (a.queryIdx, a.trainIdx)
                for a, b in matcher.knnMatch(desc, d, k=2)
                if a.distance < 0.72 * b.distance
            ]
            if len(pairs) < 12:
                continue
            l, r = np.array(pairs).T
            M, valid = cv.estimateAffinePartial2D(root[l], pts[r], ransacReprojThreshold=4)
            if M is None or valid.sum() < 12 or not 0.65 < np.linalg.norm(M[0, :2]) < 1.55:
                continue
            anchors.append([i, *M.flatten().round(6).tolist()])
        return anchors
    finally:
        cap.release()


def matrices(info):
    samples = info.get("camera", [])
    if not samples:
        return None
    a = np.array(samples)
    frames = np.arange(round(info["duration"] * info["fps"]))
    return np.stack([np.interp(frames, a[:, 0], col) for col in a[:, 1:].T], axis=1).reshape(
        -1, 2, 3
    )


def unwarp(mats, f, xy):
    if mats is None:
        return np.asarray(xy)
    m = mats[min(max(int(f), 0), len(mats) - 1)]
    return (np.asarray(xy) - m[:, 2]) @ np.linalg.inv(m[:, :2]).T


def stable(info):
    mats = matrices(info)
    if mats is None:
        return info
    points = [[f, *unwarp(mats, f, [x, y]).tolist(), k] for f, x, y, k in info["points"]]
    return dict(info, points=points)
