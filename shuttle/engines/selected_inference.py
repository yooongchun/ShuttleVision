"""Per-rally selected inference, incremental cache and resumable progress.

Only selected rallies are inferred. Each rally is padded by about one second on
both sides (and enough extra context for the models' frame windows) while keeping
absolute frame numbers. Results are cached per rally and per kind inside the
project directory, reused on later runs, and never overwrite analysis.json or
players.json. Unselected rallies keep their previous points unchanged.

Public entry point:
    run(d, info, kind, report, force_ids=()) -> (updated_info, pose_or_None)
"""

import hashlib
import json
import math
from pathlib import Path

from ..core import vision as v, media

CACHE_VERSION = 1
KINDS = ("tracknet", "pose")
PAD_SECONDS = 1.0
TRACKNET_GROUP = 8
# At 30 fps, TrackNet keeps 8-frame windows and new_tracks compares over a few
# frames; one full group of context on each side preserves boundary decisions.
TRACKNET_CONTEXT = 8
# pose/associate keep association memory for ~18 frames at 30 fps and smoothing
# windows of a few seconds; carry 2 seconds around each rally across rates.
POSE_CONTEXT_SECONDS = 2.0


def _cache_root(d):
    root = Path(d) / "cache" / "selected"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cache_file(d, kind, uid):
    # UIDs are user-supplied strings; hash them so filenames stay safe/portable.
    key = hashlib.sha256(str(uid).encode("utf8")).hexdigest()[:20]
    return _cache_root(d) / kind / (key + ".json")


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None


def _load_cache(d, kind, uid):
    entry = _read_json(_cache_file(d, kind, uid))
    if not isinstance(entry, dict) or entry.get("version") != CACHE_VERSION:
        return None
    return entry


def _save_cache(d, kind, uid, entry):
    path = _cache_file(d, kind, uid)
    path.parent.mkdir(parents=True, exist_ok=True)
    v.save(
        path,
        dict(entry, version=CACHE_VERSION, kind=kind, uid=str(uid)),
    )


def _round_frame(seconds, fps):
    return int(round(float(seconds) * float(fps)))


def _frame_limit(info, fps):
    duration = info.get("duration")
    if duration is None:
        return None
    return int(round(float(duration) * fps))


def _clamp(start, stop, limit):
    start = max(0, int(start))
    if limit is not None:
        stop = min(int(stop), limit)
    else:
        stop = int(stop)
    return start, max(start, stop)


def _span(model, rally, info, fps, *, lead, trail, align=None):
    """Absolute frame span for a rally, padded but clamped to the video."""
    start = _round_frame(rally["start"], fps) - lead
    stop = _round_frame(rally["end"], fps) + trail
    if align:
        start = (start // align) * align
        stop = int(math.ceil(stop / align)) * align
    return _clamp(start, stop, _frame_limit(info, fps))


def _fingerprint(info, rally, kind, extra):
    """Stable identity of the exact inference inputs for a cached rally.

    Span coverage is checked separately so smaller edits reuse raw frames. Pose
    depends on calibration, doubles and camera compensation, so recalibrating
    invalidates pose caches without discarding TrackNet raw detections.
    """
    payload = {
        "version": CACHE_VERSION,
        "kind": kind,
        "uid": str(rally.get("uid", "")),
        "fps": info["fps"],
        "duration": info.get("duration"),
        "height": info.get("height"),
        "cuts": info.get("cuts", []),
        "sha": info.get("sha"),
        **extra,
    }
    if kind == "pose":
        payload.update(
            corners=info.get("corners"),
            doubles=bool(info.get("doubles")),
            camera=info.get("camera", []),
        )
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode("utf8")).hexdigest()


def _protected_frames(info, target):
    """Frames belonging to rallies not being inferred in this run.

    Unselected rallies always keep their previous points. Selected rallies that
    are not part of this run (for example when force_ids targets one rally) also
    stay untouched even if their frames fall inside a context pad.
    """
    fps = info["fps"]
    target_ids = {str(r["uid"]) for r in target}
    frames = set()
    for r in info.get("rallies", []):
        if str(r.get("uid")) in target_ids:
            continue
        start = max(0, _round_frame(r["start"], fps))
        stop = _round_frame(r["end"], fps)
        frames.update(range(start, stop))
    return frames


def _selected_rallies(info):
    return [r for r in info.get("rallies", []) if r.get("selected")]


def _ranges_union(spans):
    merged = []
    for start, stop in sorted(spans):
        if stop <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], stop))
        else:
            merged.append((start, stop))
    return merged


# --------------------------------------------------------------------------- #
# TrackNet
# --------------------------------------------------------------------------- #


def _plan(d, info, selected, force, kind, lead, align=None):
    """Reuse raw detections in the intersection and infer only missing edges."""
    key = "raw" if kind == "tracknet" else "frames"
    entries, pending = {}, []
    for r in selected:
        uid = r["uid"]
        start, stop = _span(kind, r, info, info["fps"], lead=lead, trail=lead, align=align)
        fp = _fingerprint(info, r, kind, {"lead": lead, "align": align})
        cache = None if uid in force else _load_cache(d, kind, uid)
        if (not cache or cache.get("fingerprint") != fp
                or len(cache.get(key, [])) != cache["stop"] - cache["start"]
                or cache["stop"] <= start or cache["start"] >= stop):
            cache = None
        missing = []
        if cache is None:
            missing.append((start, stop))
        else:
            if start < cache["start"]:
                missing.append((start, cache["start"]))
            if stop > cache["stop"]:
                missing.append((cache["stop"], stop))
        if missing and (not r.get("selected") or (force and uid not in force)):
            continue
        entry = dict(fingerprint=fp, start=start, stop=stop, range=[start, stop], seconds=0,
                     backend="OpenCV CPU", **{key: [None] * (stop - start)})
        if cache:
            lo, hi = max(start, cache["start"]), min(stop, cache["stop"])
            entry[key][lo-start:hi-start] = cache[key][lo-cache["start"]:hi-cache["start"]]
            entry.update(seconds=cache["seconds"], backend=cache["backend"])
        entries[uid] = entry
        for lo, hi in missing:
            pending.append((uid, lo, hi))
    return entries, pending


def _merge_tracknet(d, info, report, selected, force):
    from . import tracknet

    video = media.inference_video(d, info)
    base = info.get("baseline", info["points"])
    lead = _round_frame(PAD_SECONDS, info["fps"]) + TRACKNET_CONTEXT
    entries, pending = _plan(d, info, selected, force, "tracknet", lead, TRACKNET_GROUP)
    if pending:
        merged = _ranges_union([(lo, hi) for _, lo, hi in pending])
        saved = set()

        def save_from_run(run):
            for uid, lo, hi in pending:
                if uid in saved or not run["start"] <= lo < hi <= run["stop"]:
                    continue
                entry = entries[uid]
                start = entry["start"]
                entry["raw"][lo-start:hi-start] = run["raw"][lo-run["start"]:hi-run["start"]]
                entry["seconds"] += run["seconds"] * (hi - lo) / (run["stop"] - run["start"])
                entry["backend"] = run.get("backend", "OpenCV CPU")
                if None not in entry["raw"]:
                    _save_cache(d, "tracknet", uid, entry)
                    saved.add(uid)

        runs = tracknet.infer_ranges(video, info["height"], report, merged, on_result=save_from_run)
        if any(uid not in saved for uid, _, _ in pending):
            for run in runs:
                save_from_run(run)
        if any(uid not in saved for uid, _, _ in pending):
            raise ValueError("球路分段未处理完整")

    # Union of cached inference windows, then combine exactly as the whole-match
    # path does, but on absolute frame numbers and only these frames.
    processed = [r for r in selected if str(r["uid"]) in entries]
    raw_by_frame = {}
    spans = []
    cuts = set(info.get("cuts", []))
    for r in processed:
        entry = entries.get(str(r["uid"]))
        if not entry:
            continue
        start = int(entry["start"])
        stop = int(entry["stop"])
        spans.append((start, stop))
        for k, peaks in enumerate(entry["raw"]):
            raw_by_frame[start + k] = peaks

    if not raw_by_frame:
        raise ValueError("没有可用的已选回合球路结果")

    first = min(raw_by_frame)
    last = max(raw_by_frame)
    # Use the original coarse trajectory inside the inferred window for agreement.
    coarse = list(base)
    window_points = [p for p in coarse if first <= p[0] <= last]
    local_raw = [raw_by_frame.get(f, []) for f in range(first, last + 1)]
    local_info = {
        **info,
        "points": window_points,
        "cuts": sorted(c for c in cuts if first <= c <= last),
    }
    total_seconds = round(
        sum(float(entries[str(r["uid"])].get("seconds", 0)) for r in processed),
        2,
    )
    backend = next(
        (entries[str(r["uid"])].get("backend") for r in processed),
        "OpenCV CPU",
    )
    pred = {
        "raw": local_raw,
        "selected_frames": raw_by_frame.keys(),
        "start": first,
        "seconds": total_seconds,
        "backend": backend,
    }
    report(88, "合并球路并检查模型与运动检测的一致性")
    tracknet.combine(local_info, pred, video)
    allowed = set(raw_by_frame) - _protected_frames(info, processed)
    model_points = {p[0]: p for p in local_info["points"] if p[0] in allowed}
    model_sources = {p[0]: p for p in info.get("tracking", {}).get("sources", []) if p[0] not in allowed}
    model_sources.update({p[0]: p for p in local_info["tracking"]["sources"] if p[0] in allowed})

    # Frames outside the inferred selected windows (and interiors of rallies
    # not processed in this run) keep their existing points untouched. This
    # preserves unselected coarse points for future selections.
    before = {p[0]: p for p in info.get("points", [])}
    merged_points = {f: p for f, p in before.items() if f not in allowed}
    # Track groups outside the selection must not collide with freshly numbered groups.
    group_offset = 1 + max((p[3] for p in merged_points.values()), default=-1)
    for p in model_points.values():
        p[3] += group_offset
    merged_points.update(model_points)
    info["points"] = [merged_points[f] for f in sorted(merged_points)]
    info["engine"] = "tracknet"
    final_sources = [model_sources[f] for f in sorted(model_sources)]
    counts = {"agreement": 0, "model": 0, "motion": 0}
    for _, origin, _ in final_sources:
        counts[origin] += 1
    info["tracking"] = {
        **local_info["tracking"],
        "seconds": total_seconds,
        "backend": backend,
        "counts": counts,
        "baseFrames": len([p for p in window_points if p[0] in allowed]),
        "modelFrames": len(model_points),
        "sources": final_sources,
        "selected": [str(r["uid"]) for r in processed],
        "ranges": [list(s) for s in _ranges_union(spans)],
        "partial": True,
    }
    info["baseline"] = coarse
    info["bounces"] = tracknet.bounce_candidates(info)
    return info


# --------------------------------------------------------------------------- #
# Pose
# --------------------------------------------------------------------------- #


def _merge_pose(d, info, report, force):
    from . import players

    fps = info["fps"]
    video = media.inference_video(d, info)
    context = _round_frame(POSE_CONTEXT_SECONDS, fps)
    # Also keep previously computed, still-valid tracks for deselected rallies.
    entries, pending = _plan(d, info, info["rallies"], force, "pose", context)
    region = players.far_region(info)
    total = len(pending)
    net = v.load_net(players.MODEL, players.SHA) if pending else None
    for index, (uid, start, stop) in enumerate(pending):
        def sub_report(percent, text, index=index):
            report(min(86, int(2 + 84 * (index + percent / 100) / total)), text)

        raw = players.infer_range(video, sub_report, region, start, stop, fps=fps, net=net)
        if len(raw["frames"]) != stop - start:
            raise ValueError("姿态分段读取不完整")
        entry = entries[uid]
        entry["frames"][start-entry["start"]:stop-entry["start"]] = raw["frames"]
        entry["seconds"] += raw["seconds"]
        entry["backend"] = raw.get("backend", "OpenCV CPU")
        if None not in entry["frames"]:
            _save_cache(d, "pose", uid, entry)
    if not entries:
        raise ValueError("没有可用的已选回合姿态结果")
    processed = [r for r in info["rallies"] if r["uid"] in entries]
    frames_by_abs = {}
    spans = []
    for r in processed:
        entry = entries.get(str(r["uid"]))
        if not entry:
            continue
        start = int(entry["start"])
        spans.append((start, int(entry["stop"])))
        for k, people in enumerate(entry["frames"]):
            frames_by_abs[start + k] = people

    first = min(frames_by_abs)
    last = max(frames_by_abs)
    merged_raw = {
        "frames": [frames_by_abs.get(f, []) for f in range(first, last + 1)],
        "start": first,
        "stop": last + 1,
        "seconds": round(
            sum(float(entries[str(r["uid"])].get("seconds", 0)) for r in processed),
            2,
        ),
        "backend": next(
            (entries[str(r["uid"])].get("backend") for r in processed),
            "OpenCV CPU",
        ),
    }
    # players.build already understands raw["start"] for absolute frame numbers.
    pose = players.build(info, merged_raw, report)
    pose["seconds"] = merged_raw["seconds"]
    pose["backend"] = merged_raw["backend"]
    pose["selected"] = [str(r["uid"]) for r in processed]
    pose["ranges"] = [list(s) for s in _ranges_union(spans)]
    pose["partial"] = True
    return pose


# --------------------------------------------------------------------------- #
# Public entry
# --------------------------------------------------------------------------- #


def run(d, info, kind, report, force_ids=()):
    """Infer only selected rallies, cache per rally and return merged results.

    Parameters
    ----------
    d: project directory (Path or str)
    info: full original analysis dict. ``info["rallies"]`` entries must have
          ``uid`` (str), ``selected`` (bool), ``start`` and ``end`` (seconds of
          actual play, without padding).
    kind: ``"tracknet"`` or ``"pose"``
    report: ``report(percent, text)`` progress callback
    force_ids: iterable of rally uids to recompute even if a cache hit exists.

    Returns ``(updated_info, pose_or_None)``. Never writes analysis.json or
    players.json. ``force_ids`` limits new inference to those uids when present;
    other selected rallies without cache are skipped so their saved coarse
    points/results stay as they are until explicitly selected for inference.
    """
    if kind not in KINDS:
        raise ValueError("未知分析类型")
    d = Path(d)
    report = report or (lambda *_: None)
    force = {str(x) for x in (force_ids or ())}
    fps = info.get("fps")
    if not isinstance(fps, (int, float)) or not v.usable(float(fps)):
        raise ValueError("分析记录缺少有效帧率")
    duration = info.get("duration")
    for r in info.get("rallies", []):
        if not isinstance(r.get("uid"), str) or not r["uid"]:
            raise ValueError("回合缺少有效编号")
        if not (0 <= float(r.get("start", -1)) < float(r.get("end", -1)) <= float(duration) + 0.001):
            raise ValueError("回合区间无效")
    if duration is not None and info.get("corners"):
        v.geometry(info["corners"], info["height"])
    all_selected = _selected_rallies(info)
    if not all_selected:
        report(100, "没有选中的回合")
        return info, None

    # force_ids limits new inference to those selected rallies. Valid caches for
    # other selected rallies are still merged; uncached selected rallies are left
    # untouched until a later run without force_ids includes them.
    selected_ids = {str(r["uid"]) for r in all_selected}
    unknown = force - selected_ids
    if unknown:
        raise ValueError("指定的重算回合不在已选回合中：" + ", ".join(sorted(unknown)))

    info = dict(info)
    if kind == "tracknet":
        if not (d / "video.mp4").is_file():
            raise ValueError("缺少回放副本")
        from . import tracknet

        if not tracknet.MODEL.is_file():
            raise ValueError("缺少 TrackNet 模型")
        info = _merge_tracknet(d, info, report, all_selected, force)
        report(100, "已选回合球路分析完成")
        return info, None

    from . import players

    if not info.get("corners"):
        raise ValueError("请先标定球场")
    if not players.MODEL.is_file():
        raise ValueError("缺少本地姿态模型")
    pose = _merge_pose(d, info, report, force)
    report(100, "已选回合姿态分析完成")
    return info, pose
