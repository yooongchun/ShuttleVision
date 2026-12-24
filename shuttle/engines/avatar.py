"""Cartoon avatar masking for faces of tracked players.

Phase one relies on the existing YOLOv8n-Pose tracks: each tracked player's
head is located from face keypoints (falling back to torso geometry), short
detection gaps are interpolated, and a cartoon avatar is painted over the
head. Coordinates match the 1280-wide replay grid used by pose overlays.
"""

import math

from ..core.vision import cv, np

SCOPES = ("far", "all")
MIN_RADIUS = 6.0
MAX_GAP_SECONDS = 0.45
FACE_CONFIDENCE = 0.26

# BGR colours matching the browser canvas avatar.
_WHITE = (255, 255, 255)
_HAIR = (34, 42, 59)
_SKIN = (178, 219, 255)
_BLUSH = (156, 156, 255)
_INK = (35, 35, 45)


def normalize_scope(value, default="far"):
    """Accept None/False/True, ``"far"``/``"all"`` or ``{"scope": ...}``."""
    if value is None or value is False:
        return None
    if value is True:
        return default
    if isinstance(value, str) and value in SCOPES:
        return value
    if isinstance(value, dict):
        scope = value.get("scope", default)
        if scope is None or scope is False:
            return None
        if isinstance(scope, str) and scope in SCOPES:
            return scope
    raise ValueError("请选择有效的打码范围")


def head_anchor(joints, *, min_torso=8.0):
    """Return ``(cx, cy, r)`` in 1280-wide pixels for a 17-joint pose row."""
    if not joints or len(joints) < 13:
        return None
    try:
        sx = (float(joints[5][0]) + float(joints[6][0])) / 2
        sy = (float(joints[5][1]) + float(joints[6][1])) / 2
        hx = (float(joints[11][0]) + float(joints[12][0])) / 2
        hy = (float(joints[11][1]) + float(joints[12][1])) / 2
    except (TypeError, ValueError, IndexError):
        return None
    torso = math.hypot(sx - hx, sy - hy)
    if not math.isfinite(torso) or torso < min_torso:
        return None
    ux, uy = (sx - hx) / torso, (sy - hy) / torso
    prior_x, prior_y = sx + ux * 0.42 * torso, sy + uy * 0.42 * torso
    face = []
    nose_conf = 0.0
    for i in range(min(5, len(joints))):
        p = joints[i]
        try:
            x, y, conf = float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0
        except (TypeError, ValueError, IndexError):
            continue
        if i == 0:
            nose_conf = conf
        if conf >= FACE_CONFIDENCE and math.isfinite(x) and math.isfinite(y):
            face.append((x, y))
    cx, cy = prior_x, prior_y
    if len(face) >= 2 or (len(face) == 1 and nose_conf >= 0.5):
        fx = sum(p[0] for p in face) / len(face)
        fy = sum(p[1] for p in face) / len(face)
        # Reject stray face keypoints far away from the shoulders.
        if math.hypot(fx - prior_x, fy - prior_y) <= 0.65 * torso:
            cx, cy = 0.65 * fx + 0.35 * prior_x, 0.65 * fy + 0.35 * prior_y
    radius = max(MIN_RADIUS, 0.30 * torso)
    return cx, cy, radius


def _smooth(values, sigma):
    """Small Gaussian smoothing with clamped edges (shared with the UI)."""
    n = len(values)
    if n <= 1:
        return list(values)
    radius = max(1, int(round(2 * sigma)))
    weights = [math.exp(-0.5 * (k / sigma) ** 2) for k in range(-radius, radius + 1)]
    total = sum(weights)
    out = []
    for i in range(n):
        acc = 0.0
        for k in range(-radius, radius + 1):
            j = min(n - 1, max(0, i + k))
            acc += weights[k + radius] * values[j]
        out.append(acc / total)
    return out


def _segments(entries, max_gap):
    segments = []
    for entry in entries:
        if segments and entry[0] - segments[-1][-1][0] <= max_gap:
            segments[-1].append(entry)
        else:
            segments.append([entry])
    return segments


def _dense(segment, sigma):
    """Interpolate short gaps in a segment and smooth anchor tracks."""
    frames = [e[0] for e in segment]
    cx = _smooth([e[1] for e in segment], sigma)
    cy = _smooth([e[2] for e in segment], sigma)
    radius = _smooth([e[3] for e in segment], sigma)
    out = {}
    for i, f in enumerate(frames):
        out[f] = (cx[i], cy[i], radius[i])
    for a, b in zip(range(len(segment) - 1), range(1, len(segment))):
        f0, f1 = frames[a], frames[b]
        if f1 - f0 <= 1:
            continue
        for f in range(f0 + 1, f1):
            t = (f - f0) / (f1 - f0)
            out[f] = (
                cx[a] + (cx[b] - cx[a]) * t,
                cy[a] + (cy[b] - cy[a]) * t,
                radius[a] + (radius[b] - radius[a]) * t,
            )
    return out


def plan(pose, scope="far", fps=30.0):
    """Map absolute frame numbers to avatar boxes in 1280-wide coordinates.

    ``scope="far"`` keeps only players on the far side of the net (court
    ``y > 0``), which is the side usually facing the camera. ``scope="all"``
    covers every tracked player. Long pose gaps are left unmasked rather than
    pinning an avatar to a stale position.
    """
    scope = normalize_scope(scope)
    if scope is None:
        return {}
    if not isinstance(fps, (int, float)) or not math.isfinite(fps) or fps <= 0:
        fps = 30.0
    max_gap = max(1, int(round(MAX_GAP_SECONDS * fps)))
    sigma = max(0.8, 0.09 * float(fps))
    result = {}
    for rows in pose.get("tracks", []) if isinstance(pose, dict) else []:
        entries = []
        seen = set()
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 5:
                continue
            try:
                frame = int(round(float(row[0])))
                floor_y = float(row[2]) if len(row) > 2 else 0.0
            except (TypeError, ValueError):
                continue
            if frame in seen:
                continue
            if scope == "far" and not (math.isfinite(floor_y) and floor_y > 0):
                continue
            anchor = head_anchor(row[4])
            if anchor is None:
                continue
            seen.add(frame)
            entries.append((frame, *anchor))
        entries.sort()
        for segment in _segments(entries, max_gap):
            for frame, box in _dense(segment, sigma).items():
                result.setdefault(frame, []).append(box)
    return result


def draw(image, boxes):
    """Paint opaque cartoon avatars over ``boxes`` on a BGR image in place."""
    if not boxes or image is None or image.size == 0:
        return
    height, width = image.shape[:2]
    scale = width / 1280.0
    for box in boxes:
        try:
            cx, cy, radius = float(box[0]) * scale, float(box[1]) * scale, float(box[2]) * scale
        except (TypeError, ValueError, IndexError):
            continue
        if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(radius)) or radius <= 0:
            continue
        reach = radius * 1.16
        if cx + reach < 0 or cx - reach > width or cy + reach < 0 or cy - reach > height:
            continue
        x, y = int(round(cx)), int(round(cy))
        r = max(1.0, radius)
        ai = cv.LINE_AA
        # White sticker border, hair, face, bangs, blush, eyes, smile.
        cv.circle(image, (x, int(round(y - 0.04 * r))), max(1, int(round(1.12 * r))), _WHITE, -1, ai)
        cv.circle(image, (x, int(round(y - 0.04 * r))), max(1, int(round(r))), _HAIR, -1, ai)
        cv.ellipse(
            image,
            (x, int(round(y + 0.10 * r))),
            (max(1, int(round(0.82 * r))), max(1, int(round(0.86 * r)))),
            0,
            0,
            360,
            _SKIN,
            -1,
            ai,
        )
        cv.ellipse(
            image,
            (x, int(round(y - 0.38 * r))),
            (max(1, int(round(0.82 * r))), max(1, int(round(0.32 * r)))),
            0,
            0,
            360,
            _HAIR,
            -1,
            ai,
        )
        for side in (-1, 1):
            cv.ellipse(
                image,
                (int(round(x + side * 0.50 * r)), int(round(y + 0.36 * r))),
                (max(1, int(round(0.14 * r))), max(1, int(round(0.11 * r)))),
                0,
                0,
                360,
                _BLUSH,
                -1,
                ai,
            )
        eye = max(1, int(round(0.11 * r)))
        for side in (-1, 1):
            ex, ey = int(round(x + side * 0.30 * r)), int(round(y + 0.10 * r))
            cv.circle(image, (ex, ey), eye, _INK, -1, ai)
            if r >= 10:
                cv.circle(
                    image,
                    (int(round(ex - 0.03 * r)), int(round(ey - 0.03 * r))),
                    max(1, int(round(0.04 * r))),
                    _WHITE,
                    -1,
                    ai,
                )
        cv.ellipse(
            image,
            (x, int(round(y + 0.26 * r))),
            (max(1, int(round(0.28 * r))), max(1, int(round(0.20 * r)))),
            0,
            15,
            165,
            _INK,
            max(1, int(round(0.10 * r))),
            ai,
        )
