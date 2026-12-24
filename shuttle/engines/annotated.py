"""Encode a clean replay with the selected trajectories and audio."""

import subprocess
import math
from ..core import media, vision as v
from ..core.vision import cv, np, nframes
from . import avatar as avatars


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
    tail = nframes(12, fps)  # Same 0.4 s window as the browser replay.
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

# Player movement heatmap mirrored from web/js/footheat.js: 20 cells/m fine grid
# aggregated into 0.25 m blocks for painting on the real video frame.
FOOT_HEAT_SCALE = 20
FOOT_HEAT_W = 180
FOOT_HEAT_H = 340
FOOT_HEAT_BLOCK = 5
FOOT_HEAT_BW = 36
FOOT_HEAT_BH = 68
FOOT_HEAT_RADIUS = 7
FOOT_HEAT_ALPHA = 0.5
HEAT_STOPS = [
    (0.0, 36, 88, 168),
    (0.4, 44, 178, 134),
    (0.72, 220, 216, 62),
    (1.0, 234, 84, 44),
]


def _foot_heat_step(state, floors, rally, frame, fps):
    """Accumulate visible player feet into the same 0.25 m heat blocks as the UI."""
    if state is None or state["rally"] is not rally or frame < state["frame"]:
        state = {
            "rally": rally,
            "frame": -1,
            "peak": 0,
            "blocks": np.zeros((FOOT_HEAT_BH, FOOT_HEAT_BW), np.int32),
        }
    first = math.floor(rally["start"] * fps + 0.5)
    start = max(state["frame"] + 1, first)
    end = min(
        frame,
        math.floor(rally["end"] * fps + 0.5) - 1,
        rally["land"][0] if rally.get("land") else float("inf"),
    )
    blocks = state["blocks"]
    radius = FOOT_HEAT_RADIUS
    for n in range(start, end + 1):
        for track in floors:
            xy = track.get(n)
            if xy is None:
                continue
            gx = math.floor(FOOT_HEAT_W / 2 + xy[0] * FOOT_HEAT_SCALE)
            gy = math.floor(FOOT_HEAT_H / 2 - xy[1] * FOOT_HEAT_SCALE)
            for dy in range(-radius, radius + 1):
                yy = gy + dy
                if yy < 0 or yy >= FOOT_HEAT_H:
                    continue
                dx = math.isqrt(radius * radius - dy * dy)
                x0 = max(0, gx - dx)
                x1 = min(FOOT_HEAT_W - 1, gx + dx)
                if x0 > x1:
                    continue
                row = blocks[yy // FOOT_HEAT_BLOCK]
                for bx in range(x0 // FOOT_HEAT_BLOCK, x1 // FOOT_HEAT_BLOCK + 1):
                    lo = max(x0, bx * FOOT_HEAT_BLOCK)
                    hi = min(x1, bx * FOOT_HEAT_BLOCK + FOOT_HEAT_BLOCK - 1)
                    if hi >= lo:
                        row[bx] += hi - lo + 1
                        if row[bx] > state["peak"]:
                            state["peak"] = int(row[bx])
    state["frame"] = frame
    return state


def _foot_heat_matrix(H, mats, frame, out_w):
    """Map block-grid pixel coordinates to output frame pixels."""
    # Source grid pixel (bx, by) -> centre of that 0.25 m block in court metres.
    grid = np.array(
        [[0.25, 0.0, -4.375], [0.0, -0.25, 8.375], [0.0, 0.0, 1.0]], float
    )
    matrix = H @ grid
    if mats is not None:
        m = mats[min(frame, len(mats) - 1)]
        camera = np.array(
            [[m[0, 0], m[0, 1], m[0, 2]], [m[1, 0], m[1, 1], m[1, 2]], [0.0, 0.0, 1.0]],
            float,
        )
        matrix = camera @ matrix
    scale = out_w / 1280
    return np.array([[scale, 0.0, 0.0], [0.0, scale, 0.0], [0.0, 0.0, 1.0]]) @ matrix


def foot_heat(pen, blocks, peak, H, mats, frame):
    """Paint accumulated player movement density on the current real-video frame."""
    if peak <= 0 or H is None:
        return
    ys, xs = np.nonzero(blocks)
    if not len(xs):
        return
    grid = np.zeros((FOOT_HEAT_BH, FOOT_HEAT_BW, 4), np.uint8)
    ratios = blocks[ys, xs].astype(np.float64) / float(peak)
    stops = [stop[0] for stop in HEAT_STOPS]
    for channel, index in ((2, 1), (1, 2), (0, 3)):  # BGR order
        values = [stop[index] for stop in HEAT_STOPS]
        grid[ys, xs, channel] = np.floor(np.interp(ratios, stops, values) + 0.5).astype(
            np.uint8
        )
    grid[ys, xs, 3] = 255
    matrix = _foot_heat_matrix(H, mats, frame, pen.image.shape[1])
    corners = np.array(
        [
            [0, 0, 1],
            [FOOT_HEAT_BW - 1, 0, 1],
            [FOOT_HEAT_BW - 1, FOOT_HEAT_BH - 1, 1],
            [0, FOOT_HEAT_BH - 1, 1],
        ],
        float,
    )
    projected = corners @ matrix.T
    h, w = pen.image.shape[:2]
    if (projected[:, 2] <= 0.02).any() or not np.isfinite(projected).all():
        x0, y0, x1, y1 = 0, 0, w, h
    else:
        xy = projected[:, :2] / projected[:, 2:3]
        x0 = max(0, int(math.floor(xy[:, 0].min())) - 2)
        x1 = min(w, int(math.ceil(xy[:, 0].max())) + 2)
        y0 = max(0, int(math.floor(xy[:, 1].min())) - 2)
        y1 = min(h, int(math.ceil(xy[:, 1].max())) + 2)
    if x1 <= x0 or y1 <= y0:
        return
    offset = np.array([[1.0, 0.0, -x0], [0.0, 1.0, -y0], [0.0, 0.0, 1.0]])
    warped = cv.warpPerspective(
        grid,
        offset @ matrix,
        (x1 - x0, y1 - y0),
        flags=cv.INTER_NEAREST,
        borderMode=cv.BORDER_CONSTANT,
        borderValue=(0, 0, 0, 0),
    )
    mask = warped[..., 3] != 0
    if not mask.any():
        return
    region = pen.image[y0:y1, x0:x1]
    blended = cv.addWeighted(
        warped[..., :3], FOOT_HEAT_ALPHA, region, 1 - FOOT_HEAT_ALPHA, 0
    )
    region[mask] = blended[mask]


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


def paths(pen, frame, start, floors, H, mats, history, landed):
    """Add only this frame to the retained path; never connect gaps or rallies."""
    if H is None or not floors:
        return
    layer = pen.image.copy()
    ink = Pen(layer)
    m = mats[min(frame, len(mats) - 1)] if mats is not None else None
    for side, track in enumerate(floors):
        if frame == start:
            history[side] = [[]]
        runs = history[side]
        xy = None if landed else track.get(frame)
        point = H @ [*xy, 1.0] if xy is not None else None
        if point is None or point[2] <= 0.02:
            if runs[-1]:
                runs.append([])
        else:
            runs[-1].append(point[:2] / point[2])
        color = TEAM[side % 2]
        for run in runs:
            if not run:
                continue
            points = np.asarray(run)
            if m is not None:
                points = points @ m[:, :2].T + m[:, 2]
            points = np.clip(points, -4000, 4000)
            if len(points) > 1:
                ink.polyline(points, color, 1.5)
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


def cards(pen, frame, start, tracks, launches, doubles, fps):
    """One card per player following the head; the launch speed shows briefly after a hit."""
    placed = []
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
        vx = 12 + nw + (9 if value else 0)
        w = vx + (vw if value else 0) + (5 + uw if known else 0) + 10
        h = 30
        ax, ay = head_anchor(j)
        x = int(max(4, min(1280 - w - 4, ax - w / 2)))
        y = int(max(4, ay - h - 9))

        def hits(box):
            bx, by, bw, bh = box
            return x < bx + bw + 4 and bx < x + w + 4 and y < by + bh + 3 and by < y + h + 3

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
        if value:
            org = (x + vx, y + 22)
            pen.text(value, org, 0.75, (10, 40, 60), 4)
            pen.text(value, org, 0.75, YELLOW if known else (222, 211, 201), 2)
            if known:
                pen.text("km/h", (org[0] + vw + 5, y + 21), 0.42, (138, 233, 255), 1)


def _crop(img, window, height, output):
    # Resample the master and all overlays together, preserving subpixel pans.
    x, y, w, h = window
    sx, sy = img.shape[1] / 1280, img.shape[0] / height
    dx, dy = w * sx / output[0], h * sy / output[1]
    transform = np.array([[dx, 0, x * sx + (dx - 1) / 2], [0, dy, y * sy + (dy - 1) / 2]])
    return cv.warpAffine(img, transform, output, flags=cv.INTER_LINEAR | cv.WARP_INVERSE_MAP,
                         borderMode=cv.BORDER_REPLICATE)


def encode(src, dest, info, launches=(), tracks=(), floors=(), crf=15,
           *, first=0, stop=None, index=None, denoise=False, audio_rate=None,
           windows=None, view=None, avatar=None):
    """Render just one selected interval, keeping absolute frame indices."""
    w, h = media.size(info, src)
    w, h = w - w % 2, h - h % 2
    fps = info["fps"]
    stop = round(info["duration"] * fps) if stop is None else stop
    output = (w, h)
    if windows is not None:
        from .follow_camera import output_size

        output = output_size(output, view)
    original = media.Original(src, fps, w, h, round(info["duration"] * fps))
    points = {p[0]: p for p in info["points"]}
    avatar_boxes = avatar or {}
    layers = info.get("layers", ["ball", "retain", "cards"])
    rows = info["rallies"]
    history = [[[]] for _ in floors] if "retain" in layers else None
    foot_heat_state = None
    H = mats = None
    if floors and info.get("corners"):
        from ..core import camera

        H = v.geometry(info["corners"], info["height"])[0]
        mats = camera.matrices(info)
    idx = index or 0
    audio = media.audio_filters(info, denoise=True) if denoise else ""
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
        f"{output[0]}x{output[1]}",
        "-r",
        v.frame_rate(fps),
        "-i",
        "pipe:0",
        "-ss",
        str(first / fps),
        "-t",
        str((stop - first) / fps),
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        "mov",
        "-i",
        str(src),
        "-map",
        "0:v",
        "-map",
        "1:a:0?",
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
        "pcm_s16le" if dest.suffix == ".mov" else "aac",
    ]
    if audio:
        cmd += ["-af", audio]
    if audio_rate:
        cmd += ["-ar", str(audio_rate), "-ac", "2"]
    cmd += [str(dest)]
    with original.frames(first, stop) as frames, subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        for f, raw in enumerate(frames, first):
            img = raw.copy()
            boxes = avatar_boxes.get(f)
            if boxes:
                avatars.draw(img, boxes)
            if index is None:
                while idx + 1 < len(rows) and f >= rows[idx + 1]["start"] * fps:
                    idx += 1
            r = rows[idx]
            land = r.get("land")
            at = land[0] if land else math.ceil(r["end"] * fps) - 1
            if r["start"] * fps <= f < r["end"] * fps:
                pen = Pen(img)
                rally_start = math.ceil(r["start"] * fps)
                if "footheat" in layers and H is not None:
                    foot_heat_state = _foot_heat_step(foot_heat_state, floors, r, f, fps)
                    foot_heat(
                        pen,
                        foot_heat_state["blocks"],
                        foot_heat_state["peak"],
                        H,
                        mats,
                        f,
                    )
                if "retain" in layers:
                    paths(pen, f, rally_start, floors, H, mats, history, bool(land and f > at))
                if "bones" in layers:
                    skeletons(pen, f, tracks)
                if "ball" in layers:
                    trail(pen, points, f, rally_start, fps)
                if "cards" in layers or "bones" in layers:
                    cards(pen, f, rally_start, tracks, launches if "cards" in layers else [],
                          bool(info.get("doubles")), fps)
                if "ball" in layers and land and f >= at:
                    p = tuple(round(x) for x in land[1:])
                    pen.circle(p, 19, (100, 255, 225), 3)
                    pen.text(
                        "LAND" if r.get("verified") else "LAND?",
                        (p[0] - 28, p[1] - 28),
                        0.55,
                        (255, 255, 255),
                        2,
                    )
            if windows is not None:
                img = _crop(img, windows[f - first], info["height"], output)
            proc.stdin.write(memoryview(img).cast("B"))
        proc.stdin.close()
        if proc.wait():
            raise ValueError("轨迹视频编码不完整")
