"""Offline virtual camera. Paths use the same 1280-wide coordinates as pose overlays."""

import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter

from ..core import workflow


# Maximum zoom relative to the largest inscribed rectangle of the requested aspect.
VIEWS = {"wide": (16 / 9, 1.5), "roomy": (16 / 9, 1.25), "portrait": (9 / 16, 1.0)}


def output_size(size, view):
    """Keep the source height for vertical exports from landscape footage."""
    ratio, _ = VIEWS[view]
    w, h = size
    return tuple(max(2, 2 * int(x / 2 + 0.5)) for x in (min(w, h * ratio), min(h, w / ratio)))


def _pan(frames, centers, count, width, fps):
    """Interpolate brief losses, hold then ease toward mid-court during long ones."""
    keys = dict(zip(frames, centers))
    hold = max(1, round(0.5 * fps))
    for left, right in zip([-1, *frames], [*frames, count]):
        if right - left <= hold:
            continue
        if left >= 0:
            keys[left + min(hold, (right - left) // 2)] = keys[left]
        if right - left > 4 * hold:
            keys[left + 2 * hold] = keys[right - 2 * hold] = 640.0
    times = sorted(keys)
    x = np.interp(np.arange(count), times, [keys[t] for t in times])
    x = median_filter(x, size=2 * max(1, round(0.04 * fps)) + 1, mode="nearest")
    # Ignore split steps. A symmetric filter starts panning before a fast lateral run.
    dead = width * 0.055
    for i in range(1, count):
        x[i] = min(x[i] + dead, max(x[i] - dead, x[i - 1]))
    return gaussian_filter1d(x, 0.20 * fps, mode="nearest")


def _shot(samples, count, height, fps, view):
    ratio, zoom = VIEWS[view]
    max_h = min(height, 1280 / ratio)
    h = max_h / zoom
    y = (height - h) / 2
    if not samples:
        return [[(1280 - h * ratio) / 2, y, h * ratio, h]] * count

    frames, joints = zip(*samples)
    joints = np.asarray(joints, dtype=float)
    torso = joints[:, [5, 6, 11, 12]]
    valid = torso[:, :, 2] >= 0.3
    weights = np.where(valid, torso[:, :, 2], 0)
    centers = (torso[:, :, 0] * weights).sum(axis=1) / weights.sum(axis=1)
    # Don't let the body-protection constraint snap the camera to an isolated
    # misidentification. Genuine runs persist over neighbouring observations.
    baseline = median_filter(centers, size=3, mode="nearest")
    keep = np.abs(centers - baseline) < 1280 * 0.15
    frames = np.asarray(frames)[keep].tolist()
    joints, centers = joints[keep], centers[keep]
    visible = joints[:, :, 2] >= 0.3
    low = np.where(visible[:, :, None], joints[:, :, :2], np.inf).min(axis=1)
    high = np.where(visible[:, :, None], joints[:, :, :2], -np.inf).max(axis=1)
    # One fixed height and vertical composition per shot: no bobbing on jumps or
    # zoom pumping on swings. Leave more space above raised wrists than under feet.
    top, bottom = low[:, 1].min() - height * 0.06, high[:, 1].max() + height * 0.025
    h = min(max_h, max(h, bottom - top, (high[:, 0] - low[:, 0]).max() * 1.16 / ratio))
    w = h * ratio
    y = np.clip((top + bottom - h) / 2, 0, height - h)
    x = _pan(frames, centers, count, w, fps) - w / 2
    # Prefer the smooth path, but keep visible extremities inside whenever possible.
    margin = np.minimum(w * 0.08, np.maximum(0, (w - high[:, 0] + low[:, 0]) / 2))
    left, right = high[:, 0] + margin - w, low[:, 0] - margin
    safe = np.clip(x[frames], left, right)
    x[frames] = np.where(left <= right, safe, x[frames])
    x = np.clip(x, 0, max(0, 1280 - w))
    return np.column_stack((x, np.full(count, y), np.full(count, w), np.full(count, h))).round(3).tolist()


def plan(info, pose, view):
    """Plan each padded clip independently. Use raw slots, never player identities."""
    if view not in VIEWS:
        raise ValueError("跟拍视角无效")
    if info.get("doubles"):
        raise ValueError("近场跟拍仅支持单打")
    if (not pose or not pose.get("tracks") or pose.get("doubles") or not info.get("corners")
            or pose.get("corners") != info["corners"] or pose.get("camera", []) != info.get("camera", [])):
        raise ValueError("请先按当前标定完成单打运动员分析")
    fps = info["fps"]
    cuts = set(info.get("cuts", ()))
    track = {row[0]: row[4] for row in pose["tracks"][0]}
    paths = []
    for rally, (start, end) in zip(info["rallies"], workflow.clips(info, info["rallies"])):
        first = round(start * fps)
        stop = max(first + 1, round(end * fps))
        # A run of cut frames belongs to the outgoing shot. Never smooth across it.
        # Leading cut frames have no outgoing shot in this clip; hold the first
        # composition instead of briefly showing an unrelated centre crop.
        breaks = [i for i in range(first + 1, stop) if i - 1 in cuts and i not in cuts]
        if first in cuts and breaks:
            breaks.pop(0)
        windows = []
        found = False
        for a, b in zip([first, *breaks], [*breaks, stop]):
            samples = []
            for f in range(a, b):
                j = track.get(f)
                if f in cuts or not j or sum(j[k][2] >= 0.3 for k in (5, 6, 11, 12)) < 2:
                    continue
                samples.append((f - a, j))
                if round(rally["start"] * fps) <= f < round(rally["end"] * fps):
                    found = True
            windows.extend(_shot(samples, b - a, info["height"], fps, view))
        if not found:
            raise ValueError(f"{start:.1f} 秒附近的回合缺少近场轨迹，请重新分析运动员或取消勾选该回合")
        paths.append({"first": first, "windows": windows})
    return paths
