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


def encode(src, dest, info, launches=()):
    cap = v.capture(src)
    w, h = map(int, [cap.get(3), cap.get(4)])
    if not w or not h:
        raise ValueError("回放不可用")
    points = {p[0]: p for p in info["points"]}
    from scoring import timeline

    states = timeline(info)
    rows = info["rallies"]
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
                    trail(canvas, points, f, math.ceil(r["start"] * 30))
                    # Estimated launch speed, held ~1.1 s next to the contact point.
                    shot = next(
                        (
                            q
                            for q in reversed(launches)
                            if 0 <= f - q[0] <= 33 and q[0] >= r["start"] * 30 and q[0] in points
                        ),
                        None,
                    )
                    if shot:
                        # Fixed card in the top-right corner, bright yellow figure.
                        who = shot[2] if len(shot) > 2 else ""
                        value = f"{shot[1]} km/h"
                        (ww, _), _ = cv.getTextSize(who, 0, 0.6, 2)
                        (vw, _), _ = cv.getTextSize(value, 0, 0.8, 2)
                        left = 1255 - 14 - vw - (ww + 12 if who else 0) - 14
                        panel(canvas, left, 24, 1255, 66)
                        if who:
                            cv.putText(
                                canvas, who, (left + 14, 53), 0, 0.6, (249, 243, 238), 2, cv.LINE_AA
                            )
                        org = (1255 - 14 - vw, 54)
                        cv.putText(canvas, value, org, 0, 0.8, (10, 40, 60), 5, cv.LINE_AA)
                        cv.putText(canvas, value, org, 0, 0.8, (61, 226, 255), 2, cv.LINE_AA)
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
                    left_score, right_score = f"{a:02d}", f"{b:02d}"
                    (lw, _), _ = cv.getTextSize(left_score, 0, 1.05, 2)
                    (rw, _), _ = cv.getTextSize(right_score, 0, 1.05, 2)
                    x = 25
                    board = 14 + 12 + 8 + 20 + 12 + lw + 30 + rw + 12 + 20 + 8 + 12 + 14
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
