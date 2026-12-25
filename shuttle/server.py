"""ShuttleVision loopback-only application. Start with python3 -I server.py."""

import sys
import os
import queue
import threading
import webbrowser
import json
import re
import argparse
import uuid
import traceback
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

from .core import vision as v, camera, workflow, media, collection, gallery
from .engines import tracknet, players
from .runtime_paths import sha256_file

WEB = v.ROOT / "web"
QUALITY_LABEL = {"proxy": "智能代理", "direct": "原片直读", "original": "原分辨率转码", "compact": "轻量压缩"}
PORT = 8765
HOST = f"127.0.0.1:{PORT}"
status = {}
active_jobs = {}
job_lock = threading.Lock()
# Per-project write locks isolate interactive edits from long-running imports and
# inference on other projects. Only the short read-modify-write window around
# analysis.json / players.json is serialized; media encoding and model inference
# run without holding a lock.
_project_locks = {}
_project_work_locks = {}
_project_locks_guard = threading.Lock()
# Imports are queued so a batch selected from the gallery does not spawn N
# concurrent transcodes / full-video classifiers. 2 keeps CPU/disk saturated
# without freezing the whole machine.
IMPORT_WORKERS = 2
_import_queue = queue.Queue()
_import_workers_lock = threading.Lock()
_import_workers_started = False
_import_state_lock = threading.Lock()
_pending_imports = set()  # project ids waiting in the import queue
thumb_slots = threading.Semaphore(2)


def project_lock(d):
    key = d.name if hasattr(d, "name") else str(d)
    with _project_locks_guard:
        lock = _project_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _project_locks[key] = lock
        return lock


def project_work_lock(d):
    """Serialize long media work (export/render/denoise) per project.

    Kept separate from ``project_lock`` so interactive edits on the same project
    are not blocked for the duration of an export.
    """
    key = d.name if hasattr(d, "name") else str(d)
    with _project_locks_guard:
        lock = _project_work_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _project_work_locks[key] = lock
        return lock


def _ensure_import_workers():
    global _import_workers_started
    if _import_workers_started:
        return
    with _import_workers_lock:
        if _import_workers_started:
            return
        _import_workers_started = True
        for i in range(IMPORT_WORKERS):
            threading.Thread(target=_import_worker, args=(i,), daemon=True).start()


def _import_worker(index):
    while True:
        project_id, task = _import_queue.get()
        with _import_state_lock:
            _pending_imports.discard(project_id)
            status[project_id] = dict(percent=1, text="等待分析")
        try:
            task()
        except Exception:
            traceback.print_exc()
        finally:
            _import_queue.task_done()


def enqueue_import(project_id, task):
    """Queue a background import; it starts once a worker slot is free."""
    _ensure_import_workers()
    with _import_state_lock:
        _pending_imports.add(project_id)
        status[project_id] = dict(percent=0, text="排队中")
    _import_queue.put((project_id, task))


def import_queue_position(project_id):
    """1-based position of a queued import, or 0 when it is running/unknown."""
    with _import_queue.mutex:
        for i, (pid, _) in enumerate(_import_queue.queue):
            if pid == project_id:
                return i + 1
    return 0


def sync_import_progress(project_id):
    """Refresh queue-position text for an import that is still waiting."""
    with _import_state_lock:
        if project_id not in _pending_imports:
            return status.get(project_id)
        position = import_queue_position(project_id)
        if position:
            state = dict(percent=0, text=f"排队中（第 {position} 位）")
            status[project_id] = state
            return state
        return status.get(project_id)


def huji_engine_available():
    try:
        from .engines import huji_engine
        return all(huji_engine.available(kind) for kind in huji_engine.KINDS)
    except Exception:
        return False


def huji_ready():
    """Models present and ncnn runtime can actually load a classifier."""
    try:
        from .engines import huji_engine
        if not all(huji_engine.available(kind) for kind in huji_engine.KINDS):
            return False
        huji_engine.self_check("singles")
        return True
    except Exception:
        return False


def load(d):
    # Retain legacy hand-edited fields while recomputing floor projections.
    info = json.loads((d / "analysis.json").read_text(encoding="utf8"))
    return v.review(workflow.prepare(info, has_pose=(d / "players.json").is_file()))


def raw_pose(d):
    file = d / "players.json"
    return json.loads(file.read_text(encoding="utf8")) if file.is_file() else None


def load_pose(d, info):
    return workflow.identify(info, raw_pose(d))


def reconstruct_selected(info, corners):
    if not corners:
        return []
    rows = workflow.chosen(info)
    points = []
    i = 0
    for p in info["points"]:
        while i < len(rows) and p[0] >= round(rows[i]["end"] * info["fps"]):
            i += 1
        if i == len(rows):
            break
        if p[0] >= round(rows[i]["start"] * info["fps"]):
            points.append(p)
    return v.reconstruct({**info, "points": points}, corners)


def analyse_selected(d, job, kind, force):
    def report(p, text):
        status[job] = dict(percent=min(99, p), text=text)

    try:
        with project_lock(d):
            info = load(d)
            selected = workflow.active(info)["rallies"]
            if not info["workflow"]["confirmed"]:
                raise ValueError("请先确认回合")
            if force and not any(r["uid"] == force for r in selected):
                raise ValueError("请先选择待重算回合")
            processed = {r["uid"] for r in selected}
            if kind == "opencv":
                if "baseline" in info:
                    info["points"] = info.pop("baseline")
                    info.pop("bounces", None)
                    info.pop("tracking", None)
                    info["engine"] = "opencv"
                    info["workflow"]["coverage"].pop("tracknet", None)
                report(60, "复用导入时的球影，拟合已选球路")
                info["xyz"] = reconstruct_selected(info, info["corners"])
                coverage = info["workflow"]["coverage"]
                coverage.setdefault(kind, {}).update({
                    r["uid"]: [r["start"], r["end"]] for r in info["rallies"] if r["uid"] in processed
                })
                v.save(d / "analysis.json", v.review(info))
                status[job] = dict(percent=100, text="分析完成")
                return
        # Model inference can take minutes; never hold a project lock while it runs.
        from .engines import selected_inference

        info, pose = selected_inference.run(d, info, kind, report, [force] if force else [])
        with project_lock(d):
            # Re-read so edits made while inference was running are not overwritten.
            latest = load(d)
            if pose is not None:
                # Recalibrating (or switching singles/doubles) invalidates pose made
                # against the old court. Discard instead of tagging stale results.
                if any(latest.get(k) != info.get(k) for k in ("corners", "doubles", "camera")):
                    raise ValueError("球场标定或比赛类型已更改，请重新分析姿态")
                processed = set(pose["selected"])
                file = d / "players.json"
                if file.is_file() and len(processed) < len(latest["rallies"]):
                    previous = json.loads(file.read_text(encoding="utf8"))
                    pose = workflow.merge_pose(latest, previous, pose)
                v.save(file, pose)
            else:
                processed = set(info.get("tracking", {}).get("selected", processed))
                report(91, "拟合已选回合三维轨迹")
                latest["points"] = info["points"]
                if "engine" in info:
                    latest["engine"] = info["engine"]
                if "tracking" in info:
                    latest["tracking"] = info["tracking"]
                if "baseline" in info:
                    latest["baseline"] = info["baseline"]
                if "bounces" in info:
                    latest["bounces"] = info["bounces"]
                latest["xyz"] = reconstruct_selected(latest, latest["corners"])
                for r in latest["rallies"]:
                    if r["uid"] not in processed or r["verified"] or r.get("manualLand"):
                        continue
                    first = max(r["start"], r["end"] - 1.6) * latest["fps"]
                    last = r["end"] * latest["fps"]
                    bounce = next((q for q in reversed(latest.get("bounces", [])) if first <= q[0] <= last), None)
                    if bounce:
                        r["land"] = bounce[:3]
            coverage = latest["workflow"]["coverage"]
            coverage.setdefault(kind, {}).update({
                r["uid"]: [r["start"], r["end"]] for r in latest["rallies"] if r["uid"] in processed
            })
            v.save(d / "analysis.json", v.review(latest))
            status[job] = dict(percent=100, text="分析完成")
    except Exception as e:
        traceback.print_exc()
        status[job] = dict(percent=-1, text="分析失败：" + str(e)[:160])
    finally:
        with job_lock:
            active_jobs.pop(d.name, None)


def _read_flag(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def analyse(d, name, quality="proxy", *, source=None):
    src = Path(source) if source is not None else d / "input.mp4"
    external = source is not None
    dest = d / "video.mp4"
    # Playback denoise is an explicit switch; imports always retain original audio.
    def report(p, text):
        status[d.name] = dict(percent=p, text=text)

    try:
        if external and quality != "proxy":
            raise ValueError("引用原片导入仅支持智能代理")
        # Transcoding and full-video rally classification run without a lock so
        # other projects stay fully interactive (and up to IMPORT_WORKERS imports
        # can proceed in parallel).
        if not src.is_file():
            raise ValueError("找不到要导入的视频文件")
        fps = v.source_fps(src)
        report(2, f"{QUALITY_LABEL[quality]} · 读取视频 · {fps:g} fps")
        sha = sha256_file(src)
        source_size = media.dimensions(src)
        if quality == "direct":
            src.replace(dest)
        else:
            report(5, "生成浏览器预览 · 保留帧率")
            v.normalize(src, dest, fps, quality)
        report(23, "读取回放参数")
        scan = v.probe(dest)

        # Rally recognition: Huji play-state classifier first, then RallyCut
        # (pose + audio), then the existing ball-tracker as last resort.
        rows = []
        engine = ""
        try:
            from .engines import huji_engine

            def huji_report(t):
                frac = min(1.0, t / max(1e-6, scan["duration"]))
                report(23 + int(65 * frac),
                       f"Huji 比赛状态识别 · {t:.0f} / {scan['duration']:.0f} 秒")

            rows, meta = huji_engine.detect_rallies(dest, scan, progress=huji_report, info=scan)
            if rows:
                engine = "huji"
                scan["huji"] = meta
        except Exception as exc:
            print(f"Huji 分类不可用，尝试 RallyCut：{exc}", file=sys.stderr)
        if not rows:
            try:
                from .engines import rallycut_engine

                def rc_report(t):
                    frac = min(1.0, t / max(1e-6, scan["duration"]))
                    report(23 + int(65 * frac),
                           f"RallyCut 姿态切分 · {t:.0f} / {scan['duration']:.0f} 秒")

                rows = rallycut_engine.detect_rallies(dest, scan, progress=rc_report)
                if rows:
                    engine = "rallycut"
            except Exception as exc:
                print(f"RallyCut 切分不可用，回退球影切分：{exc}", file=sys.stderr)
        if not rows:
            scan = v.detect(dest, report, direct=quality == "direct")

        out = v.finish(scan, name, sha, report, quality)
        if rows:
            out["rallies"] = rows
            out["rallies_engine"] = engine
        if scan.get("huji"):
            out["huji"] = scan["huji"]
        out["sourceSize"] = source_size
        if quality == "proxy":
            if external:
                out["sourcePath"] = str(src.resolve())
            else:
                src.replace(d / "source.mp4")
        with project_lock(d):
            v.save(d / "analysis.json", workflow.prepare(out, new=True))
        report(100, "回合识别完成")
    except Exception as e:
        traceback.print_exc()
        # This directory was allocated for this upload only. Don't leave multi-GB orphans.
        if not (d / "analysis.json").exists():
            dest.unlink(missing_ok=True)
            (d / "source.mp4").unlink(missing_ok=True)
        detail = str(e) if isinstance(e, ValueError) else "请检查视频和可用空间"
        report(-1, "回合识别失败：" + detail)
    finally:
        if not external:
            src.unlink(missing_ok=True)


def edit(d, patch):
    a = load(d)
    corners = patch["corners"]
    reference = patch.get("reference", a.get("reference", 0))
    compensate = bool(patch.get("compensate", bool(a.get("camera"))))
    if (
        corners != a["corners"]
        or compensate != bool(a.get("camera"))
        or reference != a.get("reference", 0)
    ):
        if corners is not None and (
            len(corners) != 4
            or any(len(p) != 2 or not all(abs(x) < 5000 for x in p) for p in corners)
        ):
            raise ValueError("标定点无效")
        if not isinstance(reference, int) or not 0 <= reference < round(a["duration"] * a["fps"]):
            raise ValueError("标定帧无效")
        a["reference"] = reference
        a["camera"] = camera.follow(d / "video.mp4", a, reference) if compensate and corners else []
        if compensate and corners and len(a["camera"]) < a["duration"] * 1.5:
            raise ValueError("背景特征不足，无法补偿镜头，请分段或关闭补偿")
        a["xyz"] = reconstruct_selected(a, corners)
        a["workflow"]["coverage"].pop("pose", None)
        a["corners"] = corners
    rows = patch["rallies"]
    if [(r["uid"], r["start"], r["end"], r["selected"]) for r in rows] != [
        (r["uid"], r["start"], r["end"], r["selected"]) for r in a["rallies"]
    ]:
        raise ValueError("请在回合筛选页修改区间，或刷新后重试")
    if bool(patch["doubles"]) != a["doubles"]:
        a["workflow"]["coverage"].pop("pose", None)
        a["workflow"]["focus"] = None
        for r in rows:
            r.pop("identity", None)
    workflow.validate_rows({**a, "doubles": bool(patch["doubles"])}, rows)
    # Preserve old scores if present; this editor only updates court and landing annotations.
    a.update(doubles=bool(patch["doubles"]), rallies=rows)
    v.save(d / "analysis.json", v.review(a))
    return a


def _overlay_context(d, info, a, player, raw=None):
    pose = workflow.identify(info, raw) if raw is not None else load_pose(d, info)
    if not pose:
        return (), (), ()
    from .core.analysis import analyse as summarise

    report = summarise(a, pose)
    # report["players"] is 0 when the pose no longer matches the calibration.
    if not report["players"]:
        return (), (), ()
    tracks = []
    floors = []
    for i, rows in enumerate(pose["tracks"]):
        visible = rows if player in ("all", str(i)) else []
        tracks.append({row[0]: row[4] for row in visible})
        floors.append({row[0]: row[1:3] for row in visible})
    launches = sorted(
        (
            (q["frame"], q["launch"], q["player"])
            for r in report["rallies"]
            for q in r["shots"]
        ),
        key=lambda q: q[0],
    )
    return launches, tracks, floors


def _avatar_boxes(d, info, scope):
    """Resolve cartoon-avatar boxes for a project, or raise if pose is missing/stale."""
    from .engines import avatar as avatar_engine

    scope = avatar_engine.normalize_scope(scope)
    if scope is None:
        return None
    pose = load_pose(d, info)
    if (
        not pose
        or not pose.get("tracks")
        or pose.get("doubles", False) != bool(info.get("doubles"))
        or pose.get("corners") != info.get("corners")
        or pose.get("camera", []) != info.get("camera", [])
    ):
        raise ValueError("请先完成与当前标定一致的运动员姿态分析，再启用卡通头像打码")
    boxes = avatar_engine.plan(pose, scope, info["fps"])
    if not boxes:
        raise ValueError("当前姿态结果中没有可打码的头部位置")
    return boxes


def _encode_part(src, dest, info, start, end, *, overlay, quality,
                 launches=(), tracks=(), floors=(), index=0, denoise=False,
                 audio_rate=None, windows=None, view=None, avatar=None):
    fps = info["fps"]
    first, stop = round(start * fps), round(end * fps)
    stop = max(first + 1, stop)
    if overlay or avatar:
        from .engines.annotated import encode

        render_info = info if overlay else {**info, "layers": []}
        encode(src, dest, render_info, launches, tracks, floors,
               quality["overlay" if overlay else "export"],
               first=first, stop=stop, index=index, denoise=denoise,
               audio_rate=audio_rate, windows=windows if overlay else None,
               view=view if overlay else None, avatar=avatar)
        return (stop - first) / fps
    args, filters = media.video_input(src, fps, first, stop)
    audio = media.audio_filters(info, first / fps, stop / fps, denoise=denoise)
    cmd = [
        *args, "-map", "0:v:0", "-map", "0:a:0?", "-vf", filters,
        "-c:v", "libx264", "-threads", "4", "-preset", "veryfast",
        "-pix_fmt", "yuv420p", "-crf", quality["export"], "-c:a", "pcm_s16le",
    ]
    if audio:
        cmd += ["-af", audio]
    if audio_rate:
        cmd += ["-ar", str(audio_rate), "-ac", "2"]
    v.ff([*cmd, dest])
    return (stop - first) / fps


def _concat_clips(d, manifest, target):
    listing = d / "clips.txt"
    listing.write_text("".join(manifest), encoding="ascii")
    v.ff(
        [
            "-f", "concat", "-safe", "1", "-i", listing, "-c:v", "copy",
            "-c:a", "aac", "-movflags", "+faststart", target,
        ]
    )


def export(d, overlay=False, selected_only=False, layers=None, player="all",
           denoise=None, follow=None, avatar=None):
    info = load(d)
    a = workflow.active(info) if selected_only else info
    boxes = _avatar_boxes(d, info, avatar) if avatar is not None else None
    raw = paths = None
    if follow is not None:
        from .engines.follow_camera import plan

        if not overlay or not isinstance(follow, str):
            raise ValueError("请在复盘视频中选择有效的跟拍视角")
        raw = raw_pose(d)
        paths = plan(a, raw, follow)
    if denoise is not None:
        a["audio_denoise"] = _read_flag(denoise)
    if player != "all" and player not in [str(i) for i in range(4 if a["doubles"] else 2)]:
        raise ValueError("请选择有效的球员")
    if layers is not None:
        if not isinstance(layers, list) or not set(layers) <= {"ball", "retain", "bones", "cards", "footheat"}:
            raise ValueError("请选择有效的叠加内容")
        a["layers"] = layers
    quality = v.QUALITY[a.get("quality", "compact")]
    clips = []
    src = media.master(d, a)
    target = d / ("highlight.mp4" if overlay else "rallies.mp4")
    try:
        launches, tracks, floors = (
            _overlay_context(d, info, a, player, raw) if overlay else ((), (), ())
        )
        manifest = []
        for i, (start, end) in enumerate(workflow.clips(a, a["rallies"])):
            name = d / f"part{i}.mov"
            clips.append(name)
            duration = _encode_part(
                src, name, a, start, end, overlay=overlay, quality=quality,
                launches=launches, tracks=tracks, floors=floors, index=i,
                windows=paths[i]["windows"] if paths else None, view=follow,
                denoise=bool(a.get("audio_denoise")), avatar=boxes,
            )
            manifest.append(f"file {name.name}\nduration {duration:.9f}\n")
        _concat_clips(d, manifest, target)
    finally:
        for p in clips:
            p.unlink(missing_ok=True)


def export_collection(d, overlay=False, layers=None, denoise=None, avatar=None):
    col = collection.load_collection(d)
    if not col or not col["items"]:
        raise ValueError("合集为空")
    entries = []
    for item in col["items"]:
        project_dir = v.DATA / item["project"]
        if not (project_dir / "analysis.json").is_file():
            raise ValueError(f"合集引用的源项目不存在：{item['project'][:8]}")
        info = load(project_dir)
        rally = collection.resolve_rally(info, item)
        if rally is None:
            raise ValueError(f"合集引用的回合不存在：{item['project'][:8]} / {item['rally']}")
        entries.append((project_dir, info, rally, item))
    def asset_size(project_dir, info):
        return list(media.size(info, media.master(project_dir, info)))

    first_size = asset_size(entries[0][0], entries[0][1])
    first_fps = entries[0][1]["fps"]
    for project_dir, info, rally, item in entries[1:]:
        if asset_size(project_dir, info) != first_size or abs(info["fps"] - first_fps) > 1e-6:
            raise ValueError("合集内源视频需具有相同的导出分辨率和帧率")
    clips = []
    target = d / ("highlight.mp4" if overlay else "rallies.mp4")
    try:
        manifest = []
        for i, (project_dir, info, rally, item) in enumerate(entries):
            a = {**info, "rallies": [rally]}
            if layers is not None:
                a["layers"] = layers
            if denoise is not None:
                a["audio_denoise"] = _read_flag(denoise)
            quality = v.QUALITY[a.get("quality", "compact")]
            src = media.master(project_dir, info)
            start, end = next(workflow.clips(a, a["rallies"]))
            name = d / f"part{i}.mov"
            clips.append(name)
            launches, tracks, floors = (
                _overlay_context(project_dir, info, a, "all") if overlay else ((), (), ())
            )
            boxes = _avatar_boxes(project_dir, info, avatar) if avatar is not None else None
            duration = _encode_part(
                src, name, a, start, end, overlay=overlay, quality=quality,
                launches=launches, tracks=tracks, floors=floors, index=0,
                denoise=bool(a.get("audio_denoise")), audio_rate=48000, avatar=boxes,
            )
            manifest.append(f"file {name.name}\nduration {duration:.9f}\n")
        _concat_clips(d, manifest, target)
    finally:
        for p in clips:
            p.unlink(missing_ok=True)


def collection_projects():
    projects = {}
    for path in v.DATA.glob("*/analysis.json"):
        try:
            projects[path.parent.name] = load(path.parent)
        except Exception:
            continue
    return projects


def collection_summary(d, projects=None):
    col = collection.load_collection(d)
    if not col:
        raise ValueError("合集不存在")
    if projects is None:
        projects = collection_projects()
    return collection.summary(col, projects)


def collection_list():
    projects = collection_projects()
    out = []
    for path in sorted(v.DATA.glob("*/collection.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        col = collection.load_collection(path.parent)
        if col:
            out.append(collection.summary(col, projects))
    return out


def start_import(d, name, quality="proxy", *, source=None):
    """Queue a background import for an already-allocated project directory."""
    enqueue_import(d.name, lambda: analyse(d, name, quality, source=source))


def start_path_import(src, quality="proxy", project_id=None):
    """Create a project directory for a referenced original and analyse it in the background."""
    d = v.DATA / (project_id or uuid.uuid4().hex)
    d.mkdir()
    start_import(d, src.name[:250], quality, source=src)
    return d.name


def start_gallery_import(project_id, src):
    return start_path_import(src, project_id=project_id)


def gallery_snapshot():
    with _import_state_lock:
        pending = list(_pending_imports)
    for key in pending:
        sync_import_progress(key)
    return gallery.snapshot(progress_lookup=lambda key: status.get(key))


def read_json_body(handler, message):
    n = int(handler.headers.get("Content-Length", "0"))
    if not 0 < n <= 20000:
        raise ValueError(message)
    try:
        request = json.loads(handler.rfile.read(n))
    except ValueError as exc:
        raise ValueError(message) from exc
    if not isinstance(request, dict):
        raise ValueError(message)
    return request


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def file(self, p, content_type=None):
        if not p.is_file():
            return self.send_error(404)
        size = p.stat().st_size
        start = 0
        end = size - 1
        rg = self.headers.get("Range")
        if rg:
            # Safari probes the first bytes and may seek relative to the end.
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rg)
            if m and m[1]:
                start = int(m[1])
                end = min(end, int(m[2] or end))
            elif m and m[2]:
                start = max(0, size - int(m[2]))
            else:
                start = size
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(206 if rg else 200)
        if rg:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.send_header(
            "Content-Type",
            content_type
            or {
                "js": "application/javascript",
                "mp4": "video/mp4",
                "m4v": "video/mp4",
                "mov": "video/mp4",
                "jpg": "image/jpeg",
                "css": "text/css",
                "html": "text/html; charset=utf-8",
            }[p.suffix[1:].lower()],
        )
        if p.name in ("rallies.mp4", "highlight.mp4", "clips.mp4"):
            self.send_header("Content-Disposition", "attachment; filename=" + p.name)
        left = end - start + 1
        self.send_header("Content-Length", str(left))
        self.end_headers()
        if self.command == "HEAD":
            return
        with p.open("rb") as f:
            f.seek(start)
            while left:
                block = f.read(min(left, 256 * 1024))
                if not block:
                    break
                self.wfile.write(block)
                left -= len(block)

    def send_thumb(self, fid, *, head=False):
        target = gallery.thumb_for(fid)
        if not target:
            return self.send_error(404)
        jpg = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(jpg)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        if not head:
            self.wfile.write(jpg)

    def do_HEAD(self):
        path = urlsplit(self.path).path
        if self.headers.get("Host") != HOST:
            return self.send_error(403)
        gm = re.fullmatch(r"/gallery/(media|thumb)/([0-9a-f]{20})", path)
        if gm:
            item = gallery.resolve_file(gm[2])
            if not item:
                return self.send_error(404)
            if gm[1] == "thumb":
                return self.send_thumb(gm[2], head=True)
            target = Path(item["path"])
            return self.file(target) if target.is_file() else self.send_error(404)
        match = re.fullmatch(r"/(sample|[0-9a-f]{32})/(video|source|video-denoised|source-denoised|rallies|highlight|clips)\.mp4", path)
        if not match:
            return self.send_error(404)
        d = v.DATA / match[1]
        if match[2] in ("video-denoised", "source-denoised"):
            try:
                info = load(d)
                original = match[2] == "source-denoised"
                if original and info.get("quality") != "proxy":
                    return self.send_error(404)
                with project_work_lock(d):
                    media.denoised_video(d, info, original=original)
            except Exception:
                return self.send_error(404)
        try:
            if match[2] == "source":
                info = load(d)
                if info.get("quality") != "proxy":
                    return self.send_error(404)
                target = media.master(d, info)
            else:
                target = d / (match[2] + ".mp4")
        except Exception:
            return self.send_error(404)
        self.file(target)

    def do_GET(self):
        self.route(False)

    def do_POST(self):
        self.route(True)

    def route(self, post):
        if self.headers.get("Host") != HOST or (
            post
            and (
                self.headers.get("X-Shuttle") != "1"
                or self.headers.get("Origin", f"http://{HOST}") != f"http://{HOST}"
            )
        ):
            if post:
                # Drain small request bodies so closing the socket does not reset the client connection.
                try:
                    remaining = min(int(self.headers.get("Content-Length", "0")), 1 << 20)
                except ValueError:
                    remaining = 0
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            self.close_connection = True
            return self.send_error(403)
        path = urlsplit(self.path).path
        try:
            if not post and path in (
                "/",
                "/js/app.js",
                "/js/collection.js",
                "/js/court.js",
                "/js/players.js",
                "/js/avatar.js",
                "/js/follow.js",
                "/js/footheat.js",
                "/js/workflow.js",
                "/js/selection.js",
                "/css/selection.css",
                "/js/insights.js",
                "/js/gallery.js",
                "/css/insights.css",
                "/css/gallery.css",
                "/css/app.css",
            ):
                return self.file(WEB / (path[1:] or "index.html"))
            gm = re.fullmatch(r"/gallery/(media|thumb)/([0-9a-f]{20})", path)
            if gm and not post:
                if gm[1] == "thumb":
                    return self.send_thumb(gm[2])
                item = gallery.resolve_file(gm[2])
                if not item:
                    return self.send_error(404)
                return self.file(Path(item["path"]))
            if path == "/api/gallery" and not post:
                return self.send(gallery_snapshot())
            if path == "/api/gallery/folders" and post:
                request = read_json_body(self, "文件夹参数无效")
                return self.send(gallery.add_folder(request.get("path")))
            if path == "/api/gallery/folders/remove" and post:
                request = read_json_body(self, "文件夹参数无效")
                return self.send(gallery.remove_folder(request.get("path")))
            if path == "/api/gallery/scan" and post:
                request = read_json_body(self, "扫描参数无效")
                return self.send(gallery.scan(request.get("path")))
            if path == "/api/gallery/import" and post:
                request = read_json_body(self, "导入参数无效")
                result = gallery.import_video(request.get("path"), start_import=start_gallery_import)
                result["id"] = result.pop("project")
                return self.send(result)
            if path == "/api" and not post:
                files = sorted(
                    v.DATA.glob("*/analysis.json"), key=lambda p: p.stat().st_mtime, reverse=True
                )
                library = []
                for file in files:
                    record = workflow.prepare(json.loads(file.read_text(encoding="utf8")))
                    timeline = record.get("timeline", []) if record["workflow"]["scoring"] else []
                    library.append(
                        dict(
                            id=file.parent.name,
                            name=record["name"],
                            sha=record.get("sha"),
                            doubles=record.get("doubles"),
                            duration=record["duration"],
                            count=len(record["rallies"]),
                            step=record["workflow"]["step"],
                            score=timeline[-1]["after"] if timeline else None,
                        )
                    )
                return self.send(library)
            n = int(self.headers.get("Content-Length", "0"))
            if path == "/engines" and not post:
                return self.send(
                    {"tracknet": tracknet.MODEL.is_file(), "pose": players.MODEL.is_file(), "huji": huji_ready()}
                )
            if path == "/upload" and post:
                quality = self.headers.get("X-Quality", "proxy")
                if quality not in v.QUALITY:
                    raise ValueError("未知画质选项")
                if not 32 < n < gallery.MAX_BYTES:
                    raise ValueError(f"仅支持 {gallery.MAX_BYTES // 1024**3} GB 以内的 MP4 文件")
                name = unquote(self.headers.get("X-Name", "match.mp4"))[:250]
                d = v.DATA / uuid.uuid4().hex
                d.mkdir()
                src = d / "input.mp4"
                try:
                    with src.open("xb") as f:
                        while n:
                            b = self.rfile.read(min(n, 1024**2))
                            if not b:
                                raise ValueError("文件传输中断")
                            f.write(b)
                            n -= len(b)
                except Exception:
                    src.unlink(missing_ok=True)
                    raise
                start_import(d, name, quality)
                return self.send(d.name)
            if path == "/import-path" and post:
                if not 0 < n <= 20000:
                    raise ValueError("导入参数无效")
                try:
                    request = json.loads(self.rfile.read(n))
                except ValueError as exc:
                    raise ValueError("导入参数无效") from exc
                if not isinstance(request, dict):
                    raise ValueError("导入参数无效")
                raw = request.get("path")
                if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096:
                    raise ValueError("请输入视频的完整路径")
                raw = raw.strip()
                if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
                    raw = raw[1:-1].strip()
                src = Path(raw).expanduser()
                if not src.is_absolute():
                    raise ValueError("请输入视频的完整绝对路径")
                try:
                    src = src.resolve(strict=True)
                except OSError as exc:
                    raise ValueError("找不到该视频文件") from exc
                if not src.is_file():
                    raise ValueError("该路径不是视频文件")
                if src.suffix.lower() not in gallery.VIDEO_EXT:
                    raise ValueError("仅支持 MP4 / MOV / M4V 文件")
                size = src.stat().st_size
                if not 32 < size < gallery.MAX_BYTES:
                    raise ValueError(f"仅支持 {gallery.MAX_BYTES // 1024**3} GB 以内的视频文件")
                try:
                    with src.open("rb") as stream:
                        stream.read(1)
                except OSError as exc:
                    raise ValueError("无法读取该视频文件，请检查文件权限") from exc
                name = src.name[:250]
                d = v.DATA / uuid.uuid4().hex
                d.mkdir()
                start_import(d, name, "proxy", source=src)
                return self.send(d.name)
            if path == "/api/collections" and not post:
                return self.send(collection_list())
            if path == "/api/collections" and post:
                if not 0 < n <= 20000:
                    raise ValueError("合集参数无效")
                try:
                    request = json.loads(self.rfile.read(n))
                except ValueError as exc:
                    raise ValueError("合集参数无效") from exc
                if not isinstance(request, dict):
                    raise ValueError("合集参数无效")
                cid = collection.collection_id()
                cd = v.DATA / cid
                cd.mkdir()
                data = collection.save_collection(cd, request)
                return self.send(collection.summary(data, collection_projects()))
            cm = re.fullmatch(r"/api/collections/([0-9a-f]{32})", path)
            if cm:
                cd = v.DATA / cm[1]
                if not post:
                    if not collection.collection_path(cd).is_file():
                        raise ValueError("合集不存在")
                    return self.send(collection_summary(cd))
                if not 0 < n <= 20000:
                    raise ValueError("合集参数无效")
                try:
                    request = json.loads(self.rfile.read(n))
                except ValueError as exc:
                    raise ValueError("合集参数无效") from exc
                if not isinstance(request, dict):
                    raise ValueError("合集参数无效")
                data = collection.load_collection(cd)
                if not data:
                    raise ValueError("合集不存在")
                if "name" in request:
                    data["name"] = collection.normalize_name(request["name"])
                if "items" in request:
                    data["items"] = request["items"]
                data["updated"] = time.time()
                saved = collection.save_collection(cd, data)
                return self.send(collection.summary(saved, collection_projects()))
            cem = re.fullmatch(r"/api/collections/([0-9a-f]{32})/export", path)
            if cem and post:
                if n > 1024:
                    raise ValueError("导出选项无效")
                config = json.loads(self.rfile.read(n)) if n else {}
                if isinstance(config, list):
                    config = {"layers": config}
                cd = v.DATA / cem[1]
                if not collection.collection_path(cd).is_file():
                    raise ValueError("合集不存在")
                with project_work_lock(cd):
                    export_collection(cd, overlay=bool(config.get("overlay", True)),
                                      layers=config.get("layers"),
                                      denoise=config.get("denoise"),
                                      avatar=config.get("avatar"))
                return self.send(True)
            m = re.fullmatch(
                r"/(sample|[0-9a-f]{32})/(status|video\.mp4|source\.mp4|video-denoised\.mp4|source-denoised\.mp4|audio-denoise|rallies\.mp4|highlight\.mp4|analysis|edit|export|selection|workflow|infer|thumb|render|players|follow|insights|clips\.mp4)",
                path,
            )
            if not m:
                return self.send_error(404)
            d = v.DATA / m[1]
            op = m[2]
            if not post:
                if op == "status":
                    return self.send(sync_import_progress(d.name) or dict(percent=-1, text="任务已中断"))
                if op == "insights":
                    from .core.analysis import analyse as summarise

                    info = load(d)
                    return self.send(summarise(workflow.active(info), load_pose(d, info)))
                if op == "follow":
                    from .engines.follow_camera import plan

                    view = parse_qs(urlsplit(self.path).query).get("view", [""])[0]
                    return self.send(plan(workflow.active(load(d)), raw_pose(d), view))
                if op == "players":
                    return self.send(load_pose(d, load(d)))
                if op == "analysis":
                    info = load(d)
                    info["activeJob"] = active_jobs.get(d.name)
                    return self.send(info)
                if op == "audio-denoise":
                    info = load(d)
                    original = parse_qs(urlsplit(self.path).query).get("original", ["0"])[0] == "1"
                    if original and info.get("quality") != "proxy":
                        raise ValueError("当前项目没有保留原片")
                    with project_work_lock(d):
                        media.denoised_video(d, info, original=original)
                    return self.send(True)
                if op == "thumb":
                    at = int(parse_qs(urlsplit(self.path).query)["frame"][0])
                    with thumb_slots:
                        cap = v.capture(d / "video.mp4")
                        try:
                            cap.set(1, max(0, at))
                            ok, image = cap.read()
                            if not ok:
                                return self.send_error(404)
                            h, w = image.shape[:2]
                            small = v.cv.resize(image, (240, max(1, round(240 * h / w))))
                            jpg = v.cv.imencode(".jpg", small)[1].tobytes()
                        finally:
                            cap.release()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpg)))
                    self.send_header("Cache-Control", "private, max-age=86400")
                    self.end_headers()
                    return self.wfile.write(jpg)
                if op in ("video-denoised.mp4", "source-denoised.mp4"):
                    info = load(d)
                    original = op == "source-denoised.mp4"
                    if original and info.get("quality") != "proxy":
                        raise ValueError("当前项目没有保留原片")
                    with project_work_lock(d):
                        media.denoised_video(d, info, original=original)
                    return self.file(d / op)
                if op.endswith(".mp4"):
                    if op == "source.mp4":
                        info = load(d)
                        if info.get("quality") != "proxy":
                            return self.send_error(404)
                        return self.file(media.master(d, info))
                    return self.file(d / op)
            elif op in ("selection", "workflow") and 0 < n <= 5000000:
                patch = json.loads(self.rfile.read(n))
                with project_lock(d):
                    info = load(d)
                    if op == "selection":
                        workflow.select(info, patch)
                    else:
                        workflow.configure(info, patch)
                    v.save(d / "analysis.json", v.review(info))
                if op == "selection":
                    return self.send(dict(rallies=info["rallies"], workflow=info["workflow"]))
                return self.send(info)
            elif op == "infer" and 0 < n < 1000:
                patch = json.loads(self.rfile.read(n))
                kind = patch["kind"]
                if kind not in ("tracknet", "opencv", "pose"):
                    raise ValueError("未知分析类型")
                if kind == "pose" and not load(d)["corners"]:
                    raise ValueError("请先标定球场")
                if kind == "pose" and not players.MODEL.is_file():
                    raise ValueError("缺少本地姿态模型")
                if kind == "tracknet" and not tracknet.MODEL.is_file():
                    raise ValueError("缺少 TrackNet 模型")
                with job_lock:
                    if d.name in active_jobs:
                        raise ValueError("当前项目正在分析，请刷新查看进度")
                    job = uuid.uuid4().hex
                    active_jobs[d.name] = job
                    status[job] = dict(percent=1, text="等待分析")
                threading.Thread(target=analyse_selected, args=(d, job, kind, patch.get("force")), daemon=True).start()
                return self.send(job)
            elif op == "edit" and 0 < n <= 5000000:
                patch = json.loads(self.rfile.read(n))
                with project_lock(d):
                    return self.send(edit(d, patch))
            elif op in ("export", "render"):
                if n > 1024:
                    raise ValueError("导出选项无效")
                config = json.loads(self.rfile.read(n)) if n else {}
                if isinstance(config, list):
                    config = {"layers": config}
                with project_work_lock(d):
                    export(d, op == "render", selected_only=self.headers.get("X-Selected") == "1",
                           layers=config.get("layers"), player=config.get("player", "all"),
                           denoise=config.get("denoise"), follow=config.get("follow"),
                           avatar=config.get("avatar"))
                return self.send(True)
            self.send_error(405)
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as e:
            traceback.print_exc()
            self.send({"error": str(e)[:220]}, 400)


def main(args=None):
    global PORT, HOST
    if args is None:
        parser = argparse.ArgumentParser(description="ShuttleVision local review server")
        parser.add_argument(
            "--no-browser", action="store_true", help="Run without opening a browser"
        )
        parser.add_argument("--port", type=int, default=os.getenv("SHUTTLE_PORT", "8765"))
        args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        raise SystemExit("Port must be in 1..65535")
    PORT = args.port
    HOST = f"127.0.0.1:{PORT}"
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as exc:
        raise SystemExit(f"{HOST} unavailable: {exc}. Try --port 8766") from exc
    print("ShuttleVision: http://" + HOST, "  Ctrl+C to stop", flush=True)
    headless = sys.platform.startswith("linux") and not (
        os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")
    )
    with httpd:
        if not (args.no_browser or headless):
            threading.Thread(target=webbrowser.open, args=("http://" + HOST,), daemon=True).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
