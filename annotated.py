"""Encode a clean replay with the selected trajectories, score and audio."""

import subprocess
import math
import vision as v
from vision import cv, np, nframes


class Pen:
    """Draw in 1280-wide replay coordinates on a frame of any size.

    Coordinates and sizes are given as on a 1280-wide frame and scaled to the image,
    so overlays stay sharp on an original-quality replay instead of being upscaled.
    """

    def __init__(self, image):
        self.image = image
        self.s = image.shape[1] / 1280

    def at(self, p):
        return int(round(p[0] * self.s)), int(round(p[1] * self.s))

    def thick(self, n):
        return n if n < 0 else max(1, round(n * self.s))

    def line(self, a, b, color, thick):
        cv.line(self.image, self.at(a), self.at(b), color, self.thick(thick), cv.LINE_AA)

    def circle(self, c, radius, color, thick):
        cv.circle(
            self.image, self.at(c), round(radius * self.s), color, self.thick(thick), cv.LINE_AA
        )

    def rect(self, left, top, right, bottom, color, thick, smooth=False):
        cv.rectangle(
            self.image,
            self.at((left, top)),
            self.at((right, bottom)),
            color,
            self.thick(thick),
            cv.LINE_AA if smooth else cv.LINE_8,
        )

    def polygon(self, pts, color):
        pts = np.round(np.array(pts) * self.s).astype(np.int32)
        cv.fillConvexPoly(self.image, pts, color, cv.LINE_AA)

    def polyline(self, pts, color, thick):
        line = np.round(np.array(pts) * self.s).astype(np.int32).reshape(-1, 1, 2)
        cv.polylines(self.image, [line], False, color, self.thick(thick), cv.LINE_AA)

    def ellipse(self, c, axes, color, thick):
        axes = (round(axes[0] * self.s), round(axes[1] * self.s))
        cv.ellipse(self.image, self.at(c), axes, 0, 0, 360, color, self.thick(thick), cv.LINE_AA)

    def text(self, s, org, scale, color, thick):
        cv.putText(
            self.image, s, self.at(org), 0, scale * self.s, color, self.thick(thick), cv.LINE_AA
        )

    def text_width(self, s, scale, thick):
        return round(cv.getTextSize(s, 0, scale * self.s, self.thick(thick))[0][0] / self.s)

    def panel(self, left, top, right, bottom, strength=0.45):
        """Translucent dark card: keep the court visible behind overlays."""
        left, top = self.at((max(0, left), max(0, top)))
        right, bottom = self.at((right, bottom))
        area = self.image[top:bottom, left:right]
        if area.size:
            area[:] = (area * (1 - strength) + np.array([31, 18, 10]) * strength).astype(np.uint8)
            cv.rectangle(
                self.image,
                (left, top),
                (right - 1, bottom - 1),
                (90, 80, 70),
                self.thick(1),
                cv.LINE_AA,
            )


def trail(pen, points, frame, start, fps):
    prev = None
    tail = nframes(26, fps)
    for f in range(max(start, frame - tail), frame + 1):
        if f not in points:
            continue
        _, x, y, key = points[f]
        p = round(x), round(y)
        if prev and prev[1] == key and f - prev[0] <= nframes(3, fps):
            alpha = (f - frame + tail + 1) / (tail + 1)
            thick = 2 if alpha > 0.55 else 1
            color = (round(80 * alpha), round(160 + 95 * alpha), round(120 + 105 * alpha))
            if f - prev[0] == 1:
                pen.line(prev[2], p, (30, 50, 30), thick + 1)
                pen.line(prev[2], p, color, thick)
            else:
                dist = math.dist(prev[2], p)
                n = max(1, math.ceil(dist / 9))
                for j in range(0, n, 2):
                    u = np.array(prev[2])
                    step = (p - u) / n
                    pen.line(
                        tuple((u + step * j).astype(int)),
                        tuple((u + step * (j + 1)).astype(int)),
                        color,
                        thick,
                    )
        prev = f, key, p
        if f == frame:
            pen.circle(p, 9, (20, 36, 25), 3)
            pen.circle(p, 9, (96, 255, 225), 1)


TEAM = [(209, 167, 40), (49, 118, 223)]
YELLOW = (61, 226, 255)


def head_anchor(j):
    """Point above the head from face keypoints; a raised racket arm must not move it."""
    head = [p for p in j[:5] if p[2] >= 0.26]
    sx, sy = (j[5][0] + j[6][0]) / 2, (j[5][1] + j[6][1]) / 2
    hx, hy = (j[11][0] + j[12][0]) / 2, (j[12][1] + j[11][1]) / 2
    torso = max(24, math.hypot(sx - hx, sy - hy))
    if not head:
        return sx, sy - torso * 0.6
    return sum(p[0] for p in head) / len(head), min(p[1] for p in head) - torso * 0.22


SPEED_SECONDS = 1.5  # launch speed stays on the card this long after the hit


def paths(pen, frame, start, floors, H, mats, fps, history=None):
    """Recent footwork of each player on the court floor of the real footage."""
    if H is None or not floors:
        return
    layer = pen.image.copy()
    ink = Pen(layer)
    m = mats[min(frame, len(mats) - 1)] if mats is not None else None
    for side, track in enumerate(floors):
        # Retained lines accumulate in the reference view, not in screen coordinates.
        if history is not None:
            if frame == start:
                history[side] = [[]]
            runs = history[side]
            first = frame
        else:
            runs = [[]]
            first = max(start, frame - nframes(90, fps))
        for n in range(first, frame + 1):
            xy = track.get(n)
            p = H @ [xy[0], xy[1], 1.0] if xy is not None else None
            if p is None or p[2] <= 0.02:
                if runs[-1]:
                    runs.append([])
                continue
            runs[-1].append(p[:2] / p[2])
        color = TEAM[side % 2]
        for run in runs:
            if not run:
                continue
            points = np.asarray(run)
            if m is not None:
                points = points @ m[:, :2].T + m[:, 2]
            points = np.clip(points, -4000, 4000)
            if len(points) > 1:
                ink.polyline(points, color, 1)
        if runs[-1] and frame in track:
            foot = tuple(int(t) for t in np.round(points[-1]))
            ink.ellipse(foot, (13, 5), color, 1)
    cv.addWeighted(layer, 0.5, pen.image, 0.5, 0, pen.image)


def skeletons(pen, frame, tracks):
    links = [(5, 6), (5, 7), (7, 9), (6, 8), (8, 10), (5, 11), (6, 12),
             (11, 12), (11, 13), (13, 15), (12, 14), (14, 16)]
    for i, track in enumerate(tracks):
        joints = track.get(frame)
        if joints is None:
            continue
        for a, b in links:
            if min(joints[a][2], joints[b][2]) >= 0.26:
                pen.line(joints[a], joints[b], TEAM[i % 2], 3)


def cards(pen, frame, start, tracks, launches, doubles, fps, fixed=(), scores=(0, 0)):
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
                if q[2] == side
                and start <= q[0] <= frame
                and frame - q[0] <= round(SPEED_SECONDS * fps)
            ),
            None,
        )
        name = "AB"[side % 2] + (("1" if side < 2 else "2") if doubles else "")
        known = bool(shot) and shot[1] is not None
        value = str(shot[1]) if known else ""
        fresh = bool(shot)
        nw = pen.text_width(name, 0.6, 2)
        vw = pen.text_width(value, 0.75, 2) if value else 0
        uw = pen.text_width("km/h", 0.42, 1) if known else 0
        # Score of this player's end; both partners of a doubles pair show the same one.
        pts = str(scores[side % 2]) if scores else ""
        pw = pen.text_width(pts, 0.6, 2)
        sep, vx = 12 + nw + 9, 12 + nw + 19 + pw + 9
        if not scores:
            vx = sep
        w = vx + (vw if value else 0) + (5 + uw if known else 0) + 10
        h = 30
        ax, ay = head_anchor(j)
        x = int(max(4, min(1280 - w - 4, ax - w / 2)))
        y = int(max(4, ay - h - 9))

        def hits(box):
            bx, by, bw, bh = box
            return x < bx + bw + 4 and bx < x + w + 4 and y < by + bh + 3 and by < y + h + 3

        # Never sit under the scoreboard: slide sideways toward the middle.
        for box in fixed:
            if hits(box):
                x = box[0] + box[2] + 8 if box[0] < 640 else box[0] - w - 8
        # Stack upward when two heads are close instead of overlapping.
        while y > 4 and any(hits(box) for box in placed):
            y = max(4, y - h - 4)
        placed.append((x, y, w, h))
        color = TEAM[side % 2]
        px = int(max(x + 9, min(x + w - 9, ax)))
        pen.polygon([[px - 5, y + h], [px + 5, y + h], [px, y + h + 6]], (45, 32, 24))
        pen.panel(x, y, x + w, y + h, 0.6)
        pen.rect(x, y, x + w - 1, y + h - 1, YELLOW if fresh else color, 2 if fresh else 1)
        pen.rect(x + 4, y + 7, x + 6, y + h - 8, color, -1)
        pen.text(name, (x + 12, y + 21), 0.6, (250, 250, 250), 2)
        if scores:
            pen.line((x + sep, y + 8), (x + sep, y + h - 9), (150, 150, 150), 1)
            pen.text(pts, (x + sep + 10, y + 21), 0.6, (250, 250, 250), 2)
        if value:
            org = (x + vx, y + 22)
            pen.text(value, org, 0.75, (10, 40, 60), 4)
            pen.text(value, org, 0.75, YELLOW if known else (222, 211, 201), 2)
            if known:
                pen.text("km/h", (org[0] + vw + 5, y + 21), 0.42, (138, 233, 255), 1)


def encode(src, dest, info, launches=(), tracks=(), floors=(), crf=15):
    cap = v.capture(src)
    w, h = map(int, [cap.get(3), cap.get(4)])
    if not w or not h:
        raise ValueError("回放不可用")
    fps = info["fps"]
    points = {p[0]: p for p in info["points"]}
    from scoring import timeline

    layers = info.get("layers", ["ball", "paths", "cards", "score"])
    scoring = info.get("workflow", {}).get("scoring", True) and "score" in layers
    states = timeline(info)
    rows = info["rallies"]
    history = [[[]] for _ in floors] if "retain" in layers else None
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
        str(fps),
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
        str(crf),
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
                while idx + 1 < len(rows) and f >= rows[idx + 1]["start"] * fps:
                    idx += 1
                r = rows[idx]
                land = r["land"]
                at = land[0] if land else math.ceil(r["end"] * fps) - 1
                state = states[idx]["after" if f >= at else "before"]
                a, b = state["a"], state["b"]
                if state["swapped"]:
                    a, b = b, a
                uncertain = state["unknown"] or state["estimated"]
                if r["start"] * fps <= f < r["end"] * fps:
                    pen = Pen(img)
                    first = math.ceil(r["start"] * fps)
                    if "paths" in layers or "retain" in layers:
                        paths(pen, f, first, floors, H, mats, fps, history)
                    if "bones" in layers:
                        skeletons(pen, f, tracks)
                    if "ball" in layers:
                        trail(pen, points, f, first, fps)
                    left_score, right_score = f"{a:02d}", f"{b:02d}"
                    lw = pen.text_width(left_score, 1.05, 2)
                    rw = pen.text_width(right_score, 1.05, 2)
                    x = 25
                    board = 14 + 12 + 8 + 20 + 12 + lw + 30 + rw + 12 + 20 + 8 + 12 + 14
                    # Head cards: player name, plus launch speed shortly after a hit.
                    if "cards" in layers:
                        scores = (b, a) if r.get("identity", [0])[0] % 2 else (a, b)
                        cards(
                            pen,
                            f,
                            first,
                            tracks,
                            launches,
                            bool(info.get("doubles")),
                            fps,
                            [(x, 24, board, 74)] if scoring else [],
                            scores if scoring else None,
                        )
                    if "ball" in layers and land and f >= at:
                        p = tuple(round(x) for x in land[1:])
                        pen.circle(p, 19, (100, 255, 225), 3)
                        pen.text(
                            "LAND" if r["verified"] else "LAND?",
                            (p[0] - 28, p[1] - 28),
                            0.55,
                            (255, 255, 255),
                            2,
                        )
                    if scoring:
                        # Horizontal scoreboard "A 00 : 01 B" on a translucent card.
                        pen.panel(x, 24, x + board, 98)
                        white = (250, 250, 250)
                        cx = x + 14 + 6
                        pen.circle((cx, 50), 6, (209, 167, 40), -1)
                        pen.text("A", (cx + 14, 58), 0.7, white, 2)
                        sx = cx + 14 + 20 + 12
                        pen.text(left_score, (sx, 62), 1.05, white, 2)
                        pen.text(":", (sx + lw + 9, 59), 0.95, (104, 246, 193), 2)
                        rx = sx + lw + 30
                        pen.text(right_score, (rx, 62), 1.05, white, 2)
                        bx = rx + rw + 12
                        pen.text("B", (bx, 58), 0.7, white, 2)
                        pen.rect(bx + 22, 44, bx + 33, 55, (49, 118, 223), -1)
                        pen.text(
                            "RALLY %02d%s" % (idx + 1, "  *" if uncertain else ""),
                            (x + 14, 88),
                            0.5,
                            (225, 215, 200),
                            1,
                        )
                proc.stdin.write(img.tobytes())
                f += 1
            proc.stdin.close()
            if proc.wait() or f != round(info["duration"] * fps):
                raise ValueError("轨迹视频编码不完整")
    finally:
        cap.release()
