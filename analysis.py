"""Motion metrics on valid, in-rally samples. Missing intervals stay missing."""

import math
import numpy as np
from scipy.ndimage import gaussian_filter1d

FPS = 30


def metric(rows, events, player, doubles=False):
    bins = [[] for _ in range(9)]
    hitbins = [[] for _ in range(9)]
    times = []
    speeds = []
    length = 0.0
    elapsed = 0.0
    recovery = []

    def zone(x, y):
        if abs(x) > 3.05 or abs(y) > 6.7:
            return None
        return 3 * min(2, int(abs(y) * 3 / 6.7)) + min(2, int((x + 3.05) * 3 / 6.1))

    for f, x, y, *_ in rows:
        i = zone(x, y)
        if i is not None:
            bins[i].append(f)
    times = {r[0]: r[1:3] for r in rows}
    for i, e in enumerate(events):
        if e[1] != player or e[0] not in times:
            continue
        idx = zone(*times[e[0]])
        if idx is not None:
            hitbins[idx].append(e[0])
        # This reference measures return to a fixed central zone, not tactical correctness.
        if doubles or i + 1 == len(events) or events[i + 1][1] % 2 == player % 2:
            continue
        f, g = e[0], events[i + 1][0]
        if g - f > 90 or not all(k in times for k in range(f, g + 1)):
            continue

        def centered(k):
            return math.hypot(times[k][0], abs(times[k][1]) - 3.1) <= 1.15

        if centered(f):
            continue
        back = next((k for k in range(f + 1, g + 1) if centered(k)), None)
        recovery.append((back - f) / FPS if back else None)
    if rows:
        path = np.array([r[:3] for r in rows], float)
        for piece in np.split(path, np.where(np.diff(path[:, 0]) != 1)[0] + 1):
            if len(piece) < 7:
                continue
            xy = gaussian_filter1d(piece[:, 1:], 2, axis=0, mode="nearest")
            for j in range(0, len(xy) - 6, 6):
                dist = float(np.linalg.norm(xy[j + 6] - xy[j]))
                speed = dist * 5
                if speed > 9:
                    continue
                if dist < 0.065:
                    dist = speed = 0
                length += dist
                elapsed += 0.2
                speeds.append(speed)
    return dict(
        distance=round(length, 3),
        seconds=round(elapsed, 2),
        peak=round(max(speeds, default=0), 2),
        frames=len(rows),
        interpolated=sum(r[3] for r in rows),
        returns=recovery,
        bins=bins,
        hits=hitbins,
    )


def analyse(info, pose):
    if pose and (
        pose["corners"] != info["corners"]
        or bool(pose.get("doubles")) != bool(info["doubles"])
        or pose.get("camera", []) != info.get("camera", [])
    ):
        pose = None
    pose = pose or {}
    tracks = pose.get("tracks", [])
    events = pose.get("events", [])
    from scoring import timeline
    from flights import describe, launch_speed

    xyz = {f: q for f, *q in info["xyz"]}
    xyz.update({f: q for f, *q in pose.get("rig", [])})
    observed = {p[0] for p in info["points"]}
    cuts = set(info["cuts"])
    scores = timeline(info)
    # Launch speed is solved in the calibrated reference view (camera motion removed).
    projection = None
    stable = {}
    if tracks and info["corners"]:
        import camera
        import vision

        projection = vision.geometry(info["corners"], info["height"])
        stable = {f: (x, y, k) for f, x, y, k in camera.stable(info)["points"]}

    def shot(e, nxt, end):
        row = describe(e, nxt, xyz, observed, cuts)
        row["launch"] = launch_speed(e, nxt, end, stable, cuts, projection)
        return row

    data = []
    for i, r in enumerate(info["rallies"]):
        start = round(r["start"] * FPS)
        end = round(r["end"] * FPS)
        if r["land"]:
            end = min(end, r["land"][0] + 1)
        group = [e for e in events if start <= e[0] < end - 3]
        movers = [
            metric([p for p in rows if start <= p[0] < end], group, k, info["doubles"])
            for k, rows in enumerate(tracks)
        ]
        data.append(
            dict(
                start=r["start"],
                end=r["end"],
                duration=round(r["end"] - r["start"], 2),
                players=movers,
                contacts=len(group) if tracks else None,
                score=scores[i],
                shots=[
                    shot(e, group[k + 1] if k + 1 < len(group) else None, end)
                    for k, e in enumerate(group)
                ],
            )
        )
    return dict(rallies=data, players=len(tracks))
