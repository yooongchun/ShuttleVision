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
            thick = round(1 + alpha * 4)
            color = (round(80 * alpha), round(160 + 95 * alpha), round(120 + 105 * alpha))
            if f - prev[0] == 1:
                cv.line(image, prev[2], p, (30, 50, 30), thick + 2, cv.LINE_AA)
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
            cv.circle(image, p, 12, (20, 36, 25), 4, cv.LINE_AA)
            cv.circle(image, p, 12, (96, 255, 225), 2, cv.LINE_AA)


def encode(src, dest, info):
    cap = cv.VideoCapture(str(src))
    w, h = map(int, [cap.get(3), cap.get(4)])
    if not w or not h:
        raise ValueError("回放不可用")
    points = {p[0]: p for p in info["points"]}
    a, b = info["initial"]
    uncertain = False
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
    awarded = False
    try:
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
            while True:
                ok, img = cap.read()
                if not ok:
                    break
                while idx + 1 < len(rows) and f >= rows[idx + 1]["start"] * 30:
                    idx += 1
                    awarded = False
                r = rows[idx]
                land = r["land"]
                at = land[0] if land else math.ceil(r["end"] * 30) - 1
                if f >= at and not awarded:
                    winner = r["winner"] or r["suggestion"]
                    a += winner == "A"
                    b += winner == "B"
                    awarded = True
                    uncertain |= not r["winner"] or winner == "?"
                if r["start"] * 30 <= f < r["end"] * 30:
                    canvas = img if w == 1280 else cv.resize(img, (1280, round(h * 1280 / w)))
                    trail(canvas, points, f, math.ceil(r["start"] * 30))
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
                    cv.rectangle(canvas, (25, 24), (201, 136), (37, 28, 20), -1)
                    for j, (label, val) in enumerate([("A", a), ("B", b)]):
                        y = 58 + 35 * j
                        cv.circle(canvas, (43, y - 8), 6, [(209, 167, 40), (49, 118, 223)][j], -1)
                        cv.putText(
                            canvas,
                            f"{label}  {val:>4}",
                            (58, y),
                            0,
                            0.85,
                            (250, 250, 250),
                            2,
                            cv.LINE_AA,
                        )
                    cv.putText(
                        canvas,
                        "RALLY %02d%s" % (idx + 1, "  *" if uncertain else ""),
                        (38, 122),
                        0,
                        0.57,
                        (197, 188, 160),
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
