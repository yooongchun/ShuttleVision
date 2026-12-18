"""Encode a clean replay with the selected trajectories, score and audio."""

import subprocess
import math
import vision as v
from vision import cv, np


def trail(image, points, frame, start):
    prev = None
    for f in range(max(start, frame - 26), frame + 1):
        if f not in points:
            continue
        _, x, y, key = points[f]
        p = round(x), round(y)
        if prev and prev[1] == key and f - prev[0] <= 3:
            alpha = (f - frame + 27) / 27
            thick = 2 if alpha > 0.55 else 1
            color = (round(80 * alpha), round(160 + 95 * alpha), round(120 + 105 * alpha))
            if f - prev[0] == 1:
                cv.line(image, prev[2], p, (30, 50, 30), thick + 1, cv.LINE_AA)
                cv.line(image, prev[2], p, color, thick, cv.LINE_AA)
            else:
                dist = math.dist(prev[2], p)
                n = max(1, math.ceil(dist / 9))
                for j in range(0, n, 2):
                    u = np.array(prev[2])
                    step = (p - u) / n
                    cv.line(
                        image,
                        tuple((u + step * j).astype(int)),
                        tuple((u + step * (j + 1)).astype(int)),
                        color,
                        thick,
                        cv.LINE_AA,
                    )
        prev = f, key, p
        if f == frame:
            cv.circle(image, p, 9, (20, 36, 25), 3, cv.LINE_AA)
            cv.circle(image, p, 9, (96, 255, 225), 1, cv.LINE_AA)


def panel(image, left, top, right, bottom, strength=0.45):
    """Translucent dark card: keep the court visible behind overlays."""
    left, top = max(0, left), max(0, top)
    area = image[top:bottom, left:right]
    if area.size:
        area[:] = (area * (1 - strength) + np.array([31, 18, 10]) * strength).astype(np.uint8)
        cv.rectangle(image, (left, top), (right - 1, bottom - 1), (90, 80, 70), 1, cv.LINE_AA)


TEAM = [(209, 167, 40), (49, 118, 223)]
YELLOW = (61, 226, 255)


def head_anchor(j):
    """Point above the head from face keypoints; a raised racket arm must not move it."""
    head = [p for p in j[:5] if p[2] >= 0.26]
    sx, sy = (j[5][0] + j[6][0]) / 2, (j[5][1] + j[6][1]) / 2
    hx, hy = (j[11][0] + j[12][0]) / 2, (j[11][1] + j[12][1]) / 2
    torso = max(24, math.hypot(sx - hx, sy - hy))
    if not head:
        return sx, sy - torso * 0.6
    return sum(p[0] for p in head) / len(head), min(p[1] for p in head) - torso * 0.22


SPEED_FRAMES = 45  # launch speed stays on the card for ~1.5 s after the hit


def paths(image, frame, start, floors, H, mats):
    """Recent footwork of each player on the court floor of the real footage."""
    if H is None or not floors:
        return
    layer = image.copy()
    m = mats[min(frame, len(mats) - 1)] if mats is not None else None
    for side, track in enumerate(floors):
        runs, run = [], []
        for n in range(max(start, frame - 90), frame + 1):
            xy = track.get(n)
            p = H @ [xy[0], xy[1], 1.0] if xy is not None else None
            if p is None or p[2] <= 0.02:
                if len(run) > 1:
                    runs.append(run)
                run = []
                continue
            uv = p[:2] / p[2]
            run.append(np.clip(m[:, :2] @ uv + m[:, 2] if m is not None else uv, -4000, 4000))
        if len(run) > 1:
            runs.append(run)
        color = TEAM[side % 2]
        for run in runs:
            line = np.round(run).astype(np.int32).reshape(-1, 1, 2)
            cv.polylines(layer, [line], False, color, 1, cv.LINE_AA)
        if run and frame in track:
            foot = tuple(int(t) for t in np.round(run[-1]))
            cv.ellipse(layer, foot, (13, 5), 0, 0, 360, color, 1, cv.LINE_AA)
    cv.addWeighted(layer, 0.5, image, 0.5, 0, image)


def cards(image, frame, start, tracks, launches, doubles, fixed=(), scores=(0, 0)):
    """One card per player following the head; the launch speed shows briefly after a hit."""
    placed = list(fixed)
    for side, track in enumerate(tracks):
        j = track.get(frame)
        if j is None:
            continue
        shot = next(
            (
                q
                for q in reversed(launches)
                if q[2] == side and start <= q[0] <= frame and frame - q[0] <= SPEED_FRAMES
            ),
            None,
        )
        name = "AB"[side % 2] + (("1" if side < 2 else "2") if doubles else "")
        known = bool(shot) and shot[1] is not None
        value = str(shot[1]) if known else ""
        fresh = bool(shot)
        (nw, _), _ = cv.getTextSize(name, 0, 0.6, 2)
        (vw, _), _ = cv.getTextSize(value, 0, 0.75, 2) if value else ((0, 0), 0)
        (uw, _), _ = cv.getTextSize("km/h", 0, 0.42, 1) if known else ((0, 0), 0)
        # Score of this player's end; both partners of a doubles pair show the same one.
        pts = str(scores[side % 2])
        (pw, _), _ = cv.getTextSize(pts, 0, 0.6, 2)
        sep, vx = 12 + nw + 9, 12 + nw + 19 + pw + 9
        w = vx + (vw if value else 0) + (5 + uw if known else 0) + 10
        h = 30
        ax, ay = head_anchor(j)
        x = int(max(4, min(image.shape[1] - w - 4, ax - w / 2)))
        y = int(max(4, ay - h - 9))

        def hits(box):
            bx, by, bw, bh = box
            return x < bx + bw + 4 and bx < x + w + 4 and y < by + bh + 3 and by < y + h + 3

        # Never sit under the scoreboard: slide sideways toward the middle.
        for box in fixed:
            if hits(box):
                x = box[0] + box[2] + 8 if box[0] < image.shape[1] / 2 else box[0] - w - 8
        # Stack upward when two heads are close instead of overlapping.
        while y > 4 and any(hits(box) for box in placed):
            y = max(4, y - h - 4)
        placed.append((x, y, w, h))
        color = TEAM[side % 2]
        px = int(max(x + 9, min(x + w - 9, ax)))
        cv.fillConvexPoly(
            image,
            np.array([[px - 5, y + h], [px + 5, y + h], [px, y + h + 6]], np.int32),
            (45, 32, 24),
            cv.LINE_AA,
        )
        panel(image, x, y, x + w, y + h, 0.6)
        cv.rectangle(
            image, (x, y), (x + w - 1, y + h - 1), YELLOW if fresh else color, 2 if fresh else 1
        )
        cv.rectangle(image, (x + 4, y + 7), (x + 6, y + h - 8), color, -1)
        cv.putText(image, name, (x + 12, y + 21), 0, 0.6, (250, 250, 250), 2, cv.LINE_AA)
        cv.line(image, (x + sep, y + 8), (x + sep, y + h - 9), (150, 150, 150), 1, cv.LINE_AA)
        cv.putText(image, pts, (x + sep + 10, y + 21), 0, 0.6, (250, 250, 250), 2, cv.LINE_AA)
        if value:
            org = (x + vx, y + 22)
            cv.putText(image, value, org, 0, 0.75, (10, 40, 60), 4, cv.LINE_AA)
            cv.putText(
                image, value, org, 0, 0.75, YELLOW if known else (222, 211, 201), 2, cv.LINE_AA
            )
            if known:
                cv.putText(
                    image,
                    "km/h",
                    (org[0] + vw + 5, y + 21),
                    0,
                    0.42,
                    (138, 233, 255),
                    1,
                    cv.LINE_AA,
                )


def encode(src, dest, info, launches=(), tracks=(), floors=()):
    cap = v.capture(src)
    w, h = map(int, [cap.get(3), cap.get(4)])
    if not w or not h:
        raise ValueError("回放不可用")
    points = {p[0]: p for p in info["points"]}
    from scoring import timeline

    states = timeline(info)
    rows = info["rallies"]
    H = mats = None
    if floors and info.get("corners"):
        import camera

        H = v.geometry(info["corners"], info["height"])[0]
        mats = camera.matrices(info)
    idx = 0
    # Preserve timestamps by rendering one frame per normalized frame, then use
    # the same accurate segment cutter used for the unannotated export.
    cmd = [
        v.FF,
        "-nostdin",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{w}x{h}",
        "-r",
        "30",
        "-i",
        "pipe:0",
        "-i",
        str(src),
        "-map",
        "0:v",
        "-map",
        "1:a?",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-preset",
        "veryfast",
        "-crf",
        "15",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "copy",
        str(dest),
    ]
    f = 0
    try:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
            while True:
                ok, img = cap.read()
                if not ok:
                    break
                while idx + 1 < len(rows) and f >= rows[idx + 1]["start"] * 30:
                    idx += 1
                r = rows[idx]
                land = r["land"]
                at = land[0] if land else math.ceil(r["end"] * 30) - 1
                state = states[idx]["after" if f >= at else "before"]
                a, b = state["a"], state["b"]
                if state["swapped"]:
                    a, b = b, a
                uncertain = state["unknown"] or state["estimated"]
                if r["start"] * 30 <= f < r["end"] * 30:
                    canvas = img if w == 1280 else cv.resize(img, (1280, round(h * 1280 / w)))
                    first = math.ceil(r["start"] * 30)
                    paths(canvas, f, first, floors, H, mats)
                    trail(canvas, points, f, first)
                    left_score, right_score = f"{a:02d}", f"{b:02d}"
                    (lw, _), _ = cv.getTextSize(left_score, 0, 1.05, 2)
                    (rw, _), _ = cv.getTextSize(right_score, 0, 1.05, 2)
                    x = 25
                    board = 14 + 12 + 8 + 20 + 12 + lw + 30 + rw + 12 + 20 + 8 + 12 + 14
                    # Head cards: player name, plus launch speed shortly after a hit.
                    cards(
                        canvas,
                        f,
                        first,
                        tracks,
                        launches,
                        bool(info.get("doubles")),
                        [(x, 24, board, 74)],
                        (a, b),
                    )
                    if land and f >= at:
                        p = tuple(round(x) for x in land[1:])
                        cv.circle(canvas, p, 19, (100, 255, 225), 3, cv.LINE_AA)
                        cv.putText(
                            canvas,
                            "LAND" if r["verified"] else "LAND?",
                            (p[0] - 28, p[1] - 28),
                            0,
                            0.55,
                            (255, 255, 255),
                            2,
                            cv.LINE_AA,
                        )
                    # Horizontal scoreboard "A 00 : 01 B" on a translucent card.
                    panel(canvas, x, 24, x + board, 98)
                    white = (250, 250, 250)
                    cx = x + 14 + 6
                    cv.circle(canvas, (cx, 50), 6, (209, 167, 40), -1, cv.LINE_AA)
                    cv.putText(canvas, "A", (cx + 14, 58), 0, 0.7, white, 2, cv.LINE_AA)
                    sx = cx + 14 + 20 + 12
                    cv.putText(canvas, left_score, (sx, 62), 0, 1.05, white, 2, cv.LINE_AA)
                    cv.putText(
                        canvas, ":", (sx + lw + 9, 59), 0, 0.95, (104, 246, 193), 2, cv.LINE_AA
                    )
                    rx = sx + lw + 30
                    cv.putText(canvas, right_score, (rx, 62), 0, 1.05, white, 2, cv.LINE_AA)
                    bx = rx + rw + 12
                    cv.putText(canvas, "B", (bx, 58), 0, 0.7, white, 2, cv.LINE_AA)
                    cv.rectangle(canvas, (bx + 22, 44), (bx + 33, 55), (49, 118, 223), -1)
                    cv.putText(
                        canvas,
                        "RALLY %02d%s" % (idx + 1, "  *" if uncertain else ""),
                        (x + 14, 88),
                        0,
                        0.5,
                        (225, 215, 200),
                        1,
                        cv.LINE_AA,
                    )
                    if w != 1280:
                        img = cv.resize(canvas, (w, h))
                proc.stdin.write(img.tobytes())
                f += 1
            proc.stdin.close()
            if proc.wait() or f != round(info["duration"] * 30):
                raise ValueError("轨迹视频编码不完整")
    finally:
        cap.release()
