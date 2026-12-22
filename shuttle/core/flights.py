"""Estimate trajectory descriptors between plausible consecutive opposing contacts."""

import numpy as np

from .vision import nframes, pace


def launch_speed(event, following, end, observations, cuts, projection, fps):
    """Estimate |v(0)| in km/h from one outgoing image track, not a whole-shot average.

    Use the estimated racket contact for depth and solve in image space. The display
    rig is deliberately excluded: it moves the endpoints to line up the animation.
    """
    from scipy.optimize import least_squares

    f, player, _, *contact = event
    if projection is None or len(contact) != 3 or f not in observations or f in cuts:
        return None
    H, vertical = projection
    P = np.column_stack((H[:, :2], vertical))
    origin = np.array(contact, float)
    if not np.isfinite(origin).all() or not 0 < origin[2] < 4:
        return None
    sign = 1 if player % 2 == 0 else -1
    stop = min(end, following[0] if following else end, f + nframes(11, fps))
    frames = []
    for i in range(f + 1, stop):
        if i in cuts or i - (frames[-1] if frames else f) > nframes(3, fps):
            break
        if i not in observations:
            continue
        if frames and observations[i][2] != observations[frames[0]][2]:
            break
        frames.append(i)
    if len(frames) < nframes(3, fps):
        return None
    uv = np.array([observations[i][:2] for i in frames])
    if np.linalg.norm(np.ptp(uv, axis=0)) < 12:
        return None
    # Re-anchor at the observed contact pixel at the estimated optical depth.
    depth = (P @ origin + H[:, 2])[2]
    if depth <= 0.05:
        return None
    start = np.linalg.solve(P, depth * np.r_[observations[f][:2], 1] - H[:, 2])
    if np.linalg.norm(start - origin) > 0.65 or not 0 < start[2] < 4:
        return None
    t = (np.array(frames) - f)[:, None] / fps
    # Short-window drag approximation consistent with vision.reconstruct.
    # Constrain depth via a subsequent opposing contact only if the track reaches it.
    target = None
    if following and following[1] % 2 != player % 2 and len(following) == 6:
        g = following[0]
        if (
            nframes(5, fps) <= g - f <= nframes(65, fps)
            and not any(i in cuts for i in range(f, g))
            and all(
                observations[i][2] == observations[frames[0]][2]
                for i in range(frames[0], g)
                if i in observations
            )
        ):
            target = np.array(following[3:])

    def travel(velocity, seconds):
        k = 0.20 * np.linalg.norm(velocity) + 1e-8
        return start + velocity * np.log1p(k * seconds) / k - np.array([0, 0, 4.4]) * seconds**2

    def residual(velocity):
        pos = travel(velocity, t)
        proj = pos @ P.T + H[:, 2]
        pixels = proj[:, :2] / np.maximum(0.05, proj[:, 2:])
        # A weak lateral prior resolves some of the ambiguity of short head-on shots.
        prior = [velocity[0] / 12, velocity[2] / 32]
        if target is not None:
            prior.extend((travel(velocity, (following[0] - f) / fps)[:2] - target[:2]) / 0.8)
        return np.r_[((pixels - uv) / 5).ravel(), prior]

    fit = least_squares(residual, [0, sign * 18, 4], loss="soft_l1", max_nfev=35)
    speed = np.linalg.norm(fit.x)
    error = np.linalg.norm(fit.fun[: len(t) * 2].reshape(-1, 2), axis=1) * 5
    pos = travel(fit.x, t)
    if (
        not fit.success
        or not 2 <= speed <= 140
        or sign * fit.x[1] <= 0
        or np.median(error) > 9
        or error.max() > 26
        or pos[:, 2].min() < -0.18
        or np.max(np.abs(pos[:, :2]), axis=0).dot([0, 1]) > 9
        or abs(pos[:, 0]).max() > 5
    ):
        return None
    return round(float(speed) * 3.6)


def describe(e, nxt, xyz, observed, cuts, fps):
    f, who, _, *start = e
    shot = dict(
        frame=f,
        player=who,
        kind="待判",
        speed=None,
        height=None,
        clearance=None,
        seconds=None,
        coverage=None,
    )
    if not nxt or nxt[1] % 2 == who % 2:
        return shot
    g = nxt[0]
    dt = (g - f) / fps
    if not 0.17 < dt <= 2.6 or any(t in cuts for t in range(f, g + 1)):
        return shot
    shot["seconds"] = round(dt, 2)
    samples = [(t, xyz[t]) for t in range(f, g + 1) if t in xyz and t in observed]
    coverage = len(samples) / (g - f + 1)
    shot["coverage"] = round(coverage, 2)
    if (
        coverage < 0.8
        or len(samples) < nframes(6, fps)
        or samples[0][0] != f
        or samples[-1][0] != g
    ):
        return shot
    t = np.array([s[0] for s in samples])
    p = np.array([s[1] for s in samples])
    x, y, z = p.T
    if (
        np.diff(t).max() > nframes(3, fps)
        or z.min() < 0
        or z.max() > 10
        or np.abs(x).max() > 4
        or np.abs(y).max() > 8
    ):
        return shot
    crosses = np.where(np.signbit(y[:-1]) != np.signbit(y[1:]))[0]
    speed = np.linalg.norm(np.diff(p, axis=0), axis=1) * fps / np.diff(t)
    if (
        len(crosses) != 1
        or speed.max() > 115
        or np.any(np.diff(y) * (1 if who % 2 == 0 else -1) < -pace(0.55, fps))
    ):
        return shot
    k = crosses[0]
    ratio = -y[k] / (y[k + 1] - y[k])
    net = z[k] + ratio * (z[k + 1] - z[k])
    clearance = net - 1.524
    if clearance < -0.12:
        return shot
    mean = float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum() / dt * 3.6)
    shot.update(
        speed=round(mean, 1), height=round(float(max(z)), 2), clearance=round(float(clearance), 2)
    )
    # Coarse shape labels, not stroke recognition from a trained classifier.
    if max(abs(y[0]), abs(y[-1])) <= 2.5 and max(z) < 2.45:
        kind = "网前"
    elif z[0] > 1.85 and z[0] - z[-1] > 0.55 and mean > 36 and max(z) < z[0] + 0.4:
        kind = "下压"
    elif max(z) > 3.25 and abs(y[-1]) > 3.6:
        kind = "挑球" if z[0] < 1.55 else "高远"
    elif abs(y[0]) > 3 and abs(y[-1]) < 2.6 and z[0] > 1.7:
        kind = "吊球"
    elif max(z) < 2.55 and mean > 23:
        kind = "平抽"
    else:
        kind = "待判"
    shot["kind"] = kind
    return shot
