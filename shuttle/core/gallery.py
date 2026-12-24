"""Video gallery: recursively scan registered folders, cache metadata/thumbnails and
match scanned files with analysed projects. Only reads originals; all caches live
under the project's data directory."""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import queue
import re
import threading
import time
import uuid
from pathlib import Path

from . import vision as v
from .vision import cv

VIDEO_EXT = {".mp4", ".mov", ".m4v"}
EXPORT_LABEL = "MP4 / MOV / M4V"
MAX_FILES = 5000
MAX_DEPTH = 12
MAX_BYTES = 50 * 1024**3
THUMB_WIDTH = 480
SKIP_DIRS = {"$recycle.bin", "system volume information", "node_modules"}
ID_RE = re.compile(r"[0-9a-f]{20}")

_EXPLICIT_DATE = re.compile(r"(?<!\d)(20\d{2})[-._](\d{1,2})[-._](\d{1,2})(?!\d)")
_CJK_DATE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日?")
_COMPACT_DATE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?!\d)")

_workers_lock = threading.Lock()
_workers_started = False
_job_queue: "queue.Queue[tuple[str, str]]" = queue.Queue()
_states: dict[str, "Store"] = {}
_states_lock = threading.Lock()


def _key(path):
    return os.path.normcase(str(path))


def _file_id(norm_path):
    return hashlib.sha1(norm_path.encode("utf8")).hexdigest()[:20]


def _is_hidden(name):
    return name.startswith(".") or name.lower() in SKIP_DIRS


def _date_from_parts(parts):
    """Infer YYYY-MM-DD from directory names (deepest first), then consecutive triplets."""
    def valid(y, m, d):
        try:
            return _dt.date(int(y), int(m), int(d)).isoformat()
        except ValueError:
            return None

    for index in range(len(parts) - 1, -1, -1):
        part = parts[index]
        # 2026 / 12 / 13 laid out as three nested folders.
        if index >= 2:
            y, m, d = parts[index - 2], parts[index - 1], part
            if re.fullmatch(r"20\d{2}", y) and re.fullmatch(r"\d{1,2}", m) and re.fullmatch(r"\d{1,2}", d):
                found = valid(y, m, d)
                if found:
                    return found
        for pattern in (_EXPLICIT_DATE, _CJK_DATE, _COMPACT_DATE):
            for match in pattern.finditer(part):
                found = valid(*match.groups())
                if found:
                    return found
    return None


def infer_date(rel_parts, mtime):
    found = _date_from_parts(list(rel_parts))
    if found:
        return found
    return _dt.datetime.fromtimestamp(mtime).date().isoformat()


def _within(path, root):
    try:
        path_n, root_n = _key(path), _key(root)
        return os.path.commonpath([path_n, root_n]) == root_n
    except ValueError:
        return False


def _atomic_write(path, data):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".writing")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    tmp.replace(path)


def probe(path):
    """Read basic metadata with OpenCV (no decoding of the whole file)."""
    cap = v.capture(path)
    try:
        w = int(cap.get(cv.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv.CAP_PROP_FRAME_HEIGHT))
        fps = cap.get(cv.CAP_PROP_FPS)
        frames = int(cap.get(cv.CAP_PROP_FRAME_COUNT))
    finally:
        cap.release()
    if w < 2 or h < 2 or frames < 1:
        raise ValueError("无法读取视频信息")
    if not v.usable(fps):
        fps = v.BASE_FPS
    return dict(width=w, height=h, fps=round(float(fps), 4), duration=round(frames / fps, 3))


def make_thumb(src, dest, duration=0.0):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + "." + uuid.uuid4().hex + ".jpg")
    hook = min(max(duration * 0.1, 0.0), 20.0) if duration else 1.0
    if duration:
        hook = min(hook, max(0.0, duration - 0.5))
    try:
        if v.FF:
            args = ["-ss", f"{hook:.3f}", "-protocol_whitelist", "file,pipe", "-f", "mov",
                    "-i", src, "-frames:v", "1", "-vf",
                    f"scale={THUMB_WIDTH}:-2:force_original_aspect_ratio=decrease", "-q:v", "4", tmp]
            try:
                v.ff(args)
            except Exception:
                # Some containers reject the forced demuxer hint; retry plain.
                v.ff(["-ss", f"{hook:.3f}", "-i", src, "-frames:v", "1", "-vf",
                      f"scale={THUMB_WIDTH}:-2", "-q:v", "4", tmp])
        else:
            cap = v.capture(src)
            try:
                cap.set(cv.CAP_PROP_POS_MSEC, hook * 1000)
                ok, image = cap.read()
                if not ok:
                    raise ValueError("无法读取缩略图帧")
                h, w = image.shape[:2]
                small = cv.resize(image, (THUMB_WIDTH, max(1, round(THUMB_WIDTH * h / w))))
                ok, buf = cv.imencode(".jpg", small, [int(cv.IMWRITE_JPEG_QUALITY), 82])
                if not ok:
                    raise ValueError("无法编码缩略图")
                tmp.write_bytes(buf.tobytes())
            finally:
                cap.release()
        if not tmp.is_file() or tmp.stat().st_size < 200:
            raise ValueError("缩略图生成失败")
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


class Store:
    """Per data-directory state (tests point vision.DATA at temporary roots)."""

    def __init__(self, root):
        self.root = Path(root)
        self.dir = self.root / "gallery"
        self.thumbs = self.dir / "thumbs"
        self.lock = threading.RLock()
        self.folders = []
        self.items = {}
        self.cache = {}
        self.imports = {}
        self.failures = {}
        self.queued = set()
        self.progress = {}
        self.updated = time.time()
        self.load()

    # ---------- persistence ----------
    @property
    def folders_file(self):
        return self.root / "gallery.json"

    @property
    def index_file(self):
        return self.dir / "index.json"

    def load(self):
        try:
            data = json.loads(self.folders_file.read_text(encoding="utf8"))
            folders = []
            for entry in data.get("folders", []):
                path = entry.get("path") if isinstance(entry, dict) else None
                if isinstance(path, str) and path:
                    folders.append(dict(path=path, addedAt=entry.get("addedAt", time.time())))
            self.folders = folders
        except (OSError, ValueError):
            self.folders = []
        try:
            data = json.loads(self.index_file.read_text(encoding="utf8"))
            items = {}
            for item in data.get("items", []):
                if isinstance(item, dict) and ID_RE.fullmatch(str(item.get("id", ""))) and item.get("path"):
                    items[item["id"]] = item
            self.items = items
            self.cache = data.get("cache", {}) if isinstance(data.get("cache"), dict) else {}
        except (OSError, ValueError):
            self.items, self.cache = {}, {}

    def save_folders(self):
        self.root.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.folders_file, dict(folders=self.folders, updated=time.time()))

    def save_index(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        _atomic_write(self.index_file, dict(items=list(self.items.values()), cache=self.cache))

    # ---------- helpers ----------
    def folder_roots(self):
        return [f["path"] for f in self.folders]

    def main_thumb(self, fid):
        return self.thumbs / f"{fid}.jpg"

    def _enqueue(self, fid):
        key = _key(self.index_file)
        with self.lock:
            if fid in self.queued:
                return
            self.queued.add(fid)
        _ensure_workers()
        _job_queue.put((key, fid))

    def _drop_item(self, item):
        fid = item["id"]
        with self.lock:
            self.items.pop(fid, None)
            self.cache.pop(_key(item["path"]), None)
            self.queued.discard(fid)
        self.main_thumb(fid).unlink(missing_ok=True)


def _store():
    root = str(Path(v.DATA).resolve())
    with _states_lock:
        store = _states.get(root)
        if store is None or store.root != Path(v.DATA):
            store = Store(v.DATA)
            _states[root] = store
        return store


def _store_by_key(key):
    with _states_lock:
        for store in _states.values():
            if _key(store.index_file) == key:
                return store
    return None


def _ensure_workers():
    global _workers_started
    if _workers_started:
        return
    with _workers_lock:
        if _workers_started:
            return
        _workers_started = True
        for _ in range(2):
            threading.Thread(target=_worker, daemon=True).start()


def _worker():
    while True:
        key, fid = _job_queue.get()
        try:
            store = _store_by_key(key)
            if store is not None:
                _process(store, fid)
        except Exception:
            pass
        finally:
            _job_queue.task_done()


def _process(store, fid):
    with store.lock:
        item = store.items.get(fid)
        if not item:
            store.queued.discard(fid)
            return
        item = dict(item)
    path = item["path"]
    sig = item.get("sig")
    norm_path = _key(path)
    with store.lock:
        cached = store.cache.get(norm_path)
    meta = cached if cached and cached.get("sig") == sig else None
    changed = False
    if meta is None:
        try:
            meta = probe(path)
            meta.pop("error", None)
        except Exception:
            meta = {}
            meta["error"] = "无法读取视频信息"
        meta["sig"] = sig
        with store.lock:
            store.cache[norm_path] = meta
            changed = True
    dest = store.main_thumb(fid)
    if not meta.get("error") and not dest.is_file():
        try:
            make_thumb(path, dest, meta.get("duration", 0.0))
            if meta.get("thumbError"):
                meta.pop("thumbError", None)
                changed = True
        except Exception:
            if not meta.get("thumbError"):
                meta["thumbError"] = True
                changed = True
    with store.lock:
        store.queued.discard(fid)
        if changed:
            store.save_index()


def _pending(store, item):
    cached = store.cache.get(_key(item["path"]))
    if not cached or cached.get("sig") != item.get("sig"):
        return True
    if cached.get("error"):
        return False
    return not store.main_thumb(item["id"]).is_file() and not cached.get("thumbError")


# ---------- scanning ----------
def _walk_folder(root_path):
    found = []
    root = Path(root_path)
    for base, dirs, files in os.walk(root, followlinks=False):
        rel_dir = Path(base).relative_to(root)
        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
        dirs[:] = [
            d for d in dirs
            if not _is_hidden(d)
            and not (Path(base) / d).is_symlink()
            and depth + 1 <= MAX_DEPTH
        ]
        for name in files:
            if len(found) >= MAX_FILES:
                return found, True
            if _is_hidden(name):
                continue
            if Path(name).suffix.lower() not in VIDEO_EXT:
                continue
            full = Path(base) / name
            if full.is_symlink():
                continue
            try:
                stat = full.stat()
            except OSError:
                continue
            if not stat.st_size:
                continue
            rel_parts = list((rel_dir / name).parts) if depth else [name]
            found.append((full, rel_parts, stat))
    return found, False


def _scan_store(store, only_folder=None):
    changed = False
    truncated = False
    pending_ids = []
    with store.lock:
        folders = list(store.folders)
    target_keys = None
    if only_folder is not None:
        target_keys = {only_folder}
    for folder in folders:
        fkey = _key(folder["path"])
        if target_keys is not None and fkey not in target_keys:
            continue
        folder_path = Path(folder["path"])
        if not folder_path.is_dir():
            continue
        found, cut = _walk_folder(folder_path)
        truncated = truncated or cut
        seen = set()
        new_items = []
        for full, rel_parts, stat in found:
            norm_path = _key(full.resolve())
            fid = _file_id(norm_path)
            sig = f"{stat.st_size}:{stat.st_mtime_ns}"
            seen.add(fid)
            entry = dict(
                id=fid, path=str(full.resolve()), folder=folder["path"],
                rel="/".join(rel_parts), name=full.name, size=stat.st_size,
                mtime=int(stat.st_mtime), date=infer_date(rel_parts[:-1], stat.st_mtime), sig=sig,
            )
            new_items.append(entry)
        with store.lock:
            # Drop entries under this folder that vanished or changed folder associations.
            for fid, item in list(store.items.items()):
                if _within(item["path"], folder["path"]) and fid not in seen:
                    store._drop_item(item)
                    changed = True
            for entry in new_items:
                previous = store.items.get(entry["id"])
                if previous != entry:
                    # A previously analysed/queued file that changed invalidates its thumbnail.
                    if previous and previous.get("sig") != entry["sig"]:
                        store.cache.pop(_key(entry["path"]), None)
                        store.main_thumb(entry["id"]).unlink(missing_ok=True)
                    store.items[entry["id"]] = entry
                    changed = True
            store.updated = time.time()
            pending_ids.extend(entry["id"] for entry in new_items if _pending(store, entry))
            if changed:
                store.save_index()
    for fid in pending_ids:
        store._enqueue(fid)
    return truncated


def add_folder(raw):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 4096:
        raise ValueError("请输入文件夹的完整路径")
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    src = Path(raw).expanduser()
    if not src.is_absolute():
        raise ValueError("请输入文件夹的完整绝对路径")
    try:
        src = src.resolve(strict=True)
    except OSError as exc:
        raise ValueError("找不到该文件夹") from exc
    if not src.is_dir():
        raise ValueError("该路径不是文件夹")
    try:
        os.listdir(src)
    except OSError as exc:
        raise ValueError("无法读取该文件夹，请检查权限") from exc
    store = _store()
    with store.lock:
        roots = store.folder_roots()
        for root in roots:
            if _key(root) == _key(src):
                raise ValueError("该文件夹已在列表中")
            if _within(src, root):
                raise ValueError("该文件夹已包含在已添加的文件夹中")
        # Adding a parent replaces any registered sub-folders.
        store.folders = [f for f in store.folders if not _within(f["path"], src)]
        store.folders.append(dict(path=str(src), addedAt=time.time()))
        store.save_folders()
    _scan_store(store)
    return snapshot()


def remove_folder(raw):
    if not isinstance(raw, str) or not raw:
        raise ValueError("文件夹参数无效")
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    try:
        target = Path(raw).expanduser()
        if target.is_absolute():
            raw = str(target.resolve())
    except OSError:
        pass
    store = _store()
    removed = False
    with store.lock:
        keep = []
        for folder in store.folders:
            if _key(folder["path"]) == _key(raw):
                removed = True
            else:
                keep.append(folder)
        if not removed:
            raise ValueError("该文件夹不在列表中")
        store.folders = keep
        store.save_folders()
        for item in [i for i in store.items.values() if _within(i["path"], raw) and
                     not any(_within(i["path"], f["path"]) for f in store.folders)]:
            store._drop_item(item)
        store.save_index()
    return snapshot()


def scan(raw_path=None):
    store = _store()
    if raw_path is not None:
        if not isinstance(raw_path, str) or not raw_path:
            raise ValueError("文件夹参数无效")
        target = _key(Path(raw_path).resolve())
        with store.lock:
            known = {_key(f["path"]) for f in store.folders}
        if target not in known:
            raise ValueError("该文件夹不在列表中")
        _scan_store(store, target)
    else:
        _scan_store(store)
    return snapshot()


# ---------- project matching / snapshot ----------
def _project_summaries():
    out = []
    try:
        files = list(v.DATA.glob("*/analysis.json"))
    except OSError:
        return out
    for file in files:
        try:
            info = json.loads(file.read_text(encoding="utf8"))
            if not isinstance(info, dict):
                continue
            wf = info.get("workflow") or {}
            rows = info.get("rallies") or []
            step = wf.get("step") if isinstance(wf.get("step"), int) else 5
            if isinstance(rows, list):
                selected = sum(1 for r in rows if isinstance(r, dict) and r.get("selected", True))
                rallies = len(rows)
            else:
                selected = rallies = 0
            out.append(dict(
                id=file.parent.name, name=str(info.get("name") or file.parent.name),
                step=step, rallies=rallies, selected=selected,
                duration=float(info.get("duration") or 0), quality=info.get("quality"),
                doubles=bool(info.get("doubles")), sourcePath=info.get("sourcePath"),
                updated=int(file.stat().st_mtime),
            ))
        except (OSError, ValueError):
            continue
    return out


def _progress(progress_lookup, pid):
    if progress_lookup is None:
        return None
    try:
        state = progress_lookup(pid)
    except Exception:
        return None
    if isinstance(state, dict):
        return dict(percent=state.get("percent", 0), text=str(state.get("text", "")))
    return None


def snapshot(*, progress_lookup=None):
    store = _store()
    projects = _project_summaries()
    by_source = {}
    for project in projects:
        source = project.get("sourcePath")
        if isinstance(source, str) and source:
            key = _key(Path(source).resolve())
            previous = by_source.get(key)
            if previous is None or project["updated"] > previous["updated"]:
                by_source[key] = project
    projects_by_id = {p["id"]: p for p in projects}
    with store.lock:
        folders = list(store.folders)
        items = list(store.items.values())
        cache = dict(store.cache)
        imports = dict(store.imports)
        failures = dict(store.failures)
    # Resolve in-flight imports: finished projects are matched by sourcePath; failed ones release.
    for key, pid in list(imports.items()):
        if pid in projects_by_id:
            with store.lock:
                store.imports.pop(key, None)
                store.failures.pop(key, None)
            continue
        progress = _progress(progress_lookup, pid)
        if progress and progress["percent"] < 0:
            with store.lock:
                store.imports.pop(key, None)
                store.failures[key] = progress["text"] or "导入失败"
            continue
    with store.lock:
        imports = dict(store.imports)
        failures = dict(store.failures)
    counts = {f["path"]: 0 for f in folders}
    seen_sources = set()
    out_items = []
    pending = 0
    stats = dict(total=0, analyzed=0, analyzing=0, bytes=0)
    for item in sorted(items, key=lambda i: (i["mtime"], i["name"]), reverse=True):
        key = _key(item["path"])
        if key in seen_sources:
            continue
        seen_sources.add(key)
        cached = cache.get(key)
        meta = cached if cached and cached.get("sig") == item.get("sig") else {}
        project = by_source.get(key)
        progress = None
        error = None
        if item["folder"] in counts:
            counts[item["folder"]] += 1
        if project:
            status = "analyzed"
            stats["analyzed"] += 1
        elif key in imports:
            status = "analyzing"
            progress = _progress(progress_lookup, imports[key])
            if progress is None:
                progress = dict(percent=0, text="等待分析")
        else:
            status = "unanalyzed"
            error = failures.pop(key, None)
            if error:
                with store.lock:
                    store.failures.pop(key, None)
        if _pending(store, item):
            pending += 1
        thumb = store.main_thumb(item["id"]).is_file()
        full = dict(
            id=item["id"], name=item["name"], path=item["path"], folder=item["folder"],
            rel=item["rel"], date=item["date"], size=item["size"], mtime=item["mtime"],
            duration=meta.get("duration"), width=meta.get("width"), height=meta.get("height"),
            fps=meta.get("fps"), thumb=thumb, status=status, project=project,
            progress=progress, error=error, probeError=meta.get("error") or None,
            tooLarge=item["size"] >= MAX_BYTES,
            stamp=f"{item['size']}-{item.get('sig', '').split(':')[-1]}",
        )
        out_items.append(full)
        stats["total"] += 1
        stats["bytes"] += item["size"]
        if status == "analyzing":
            stats["analyzing"] += 1
    unlinked = []
    for project in sorted(projects, key=lambda p: p["updated"], reverse=True):
        source = project.get("sourcePath")
        key = _key(Path(source).resolve()) if isinstance(source, str) and source else None
        if key and (key in seen_sources or key in imports):
            continue
        unlinked.append({**project, "sourcePath": source})
    stats["unlinked"] = len(unlinked)
    stats["pending"] = pending
    folder_list = [dict(path=f["path"], count=counts.get(f["path"], 0),
                        exists=Path(f["path"]).is_dir()) for f in folders]
    return dict(folders=folder_list, items=out_items, unlinked=unlinked, stats=stats,
                active=bool(pending or stats["analyzing"]))


# ---------- media & thumbnails ----------
def resolve_file(fid):
    if not isinstance(fid, str) or not ID_RE.fullmatch(fid):
        return None
    store = _store()
    with store.lock:
        item = store.items.get(fid)
        folders = store.folder_roots()
    if not item:
        return None
    path = Path(item["path"])
    if not any(_within(path, root) for root in folders):
        return None
    if path.suffix.lower() not in VIDEO_EXT or not path.is_file():
        return None
    return item


def thumb_for(fid, *, generate=True):
    item = resolve_file(fid)
    if not item:
        return None
    store = _store()
    dest = store.main_thumb(fid)
    if dest.is_file():
        return dest
    if not generate:
        store._enqueue(fid)
        return None
    # Generate inline only if a slot is free; otherwise let the background worker do it.
    if not _ensure_slot():
        store._enqueue(fid)
        return None
    try:
        if dest.is_file():
            return dest
        cached = store.cache.get(_key(item["path"]))
        duration = cached.get("duration", 0.0) if cached and cached.get("sig") == item.get("sig") else 0.0
        try:
            make_thumb(item["path"], dest, duration)
        except Exception:
            return None
        return dest
    finally:
        _slots.release()


_slots = threading.BoundedSemaphore(2)


def _ensure_slot():
    return _slots.acquire(blocking=False)


# ---------- import from gallery ----------
def import_video(raw_path, *, start_import, progress_lookup=None):
    """Validate that a scanned video may be imported, register it and start the job.

    ``start_import(project_id, path)`` creates the project directory and starts the
    existing proxy/analysis pipeline in a background thread (any return value is
    ignored). Returns a dict with ``project`` (id), ``existing`` (already analysed)
    and ``analyzing``."""
    if not isinstance(raw_path, str) or not raw_path.strip() or len(raw_path) > 4096:
        raise ValueError("视频路径无效")
    src = Path(raw_path.strip()).expanduser()
    if not src.is_absolute():
        raise ValueError("视频路径无效")
    try:
        src = src.resolve(strict=True)
    except OSError as exc:
        raise ValueError("找不到该视频文件") from exc
    if not src.is_file():
        raise ValueError("该路径不是视频文件")
    if src.suffix.lower() not in VIDEO_EXT:
        raise ValueError(f"仅支持 {EXPORT_LABEL} 文件")
    store = _store()
    with store.lock:
        roots = store.folder_roots()
    if not any(_within(src, root) for root in roots):
        raise ValueError("请先将视频所在文件夹添加到画廊")
    size = src.stat().st_size
    if size <= 32 or size >= MAX_BYTES:
        raise ValueError(f"仅支持 {MAX_BYTES // 1024**3} GB 以内的视频文件")
    key = _key(src)
    for project in _project_summaries():
        source = project.get("sourcePath")
        if isinstance(source, str) and source and _key(Path(source).resolve()) == key:
            return dict(project=project["id"], existing=True, analyzing=False)
    with store.lock:
        pid = store.imports.get(key)
        if pid:
            return dict(project=pid, existing=True, analyzing=True)
        store.failures.pop(key, None)
        try:
            with src.open("rb") as stream:
                stream.read(1)
        except OSError as exc:
            raise ValueError("无法读取该视频文件，请检查文件权限") from exc
        pid = uuid.uuid4().hex
        store.imports[key] = pid
    try:
        try:
            started = start_import(pid, src)
        except TypeError as exc:
            # Also accept single-argument starters that allocate their own project ID.
            if "positional argument" not in str(exc):
                raise
            started = start_import(src)
    except Exception:
        with store.lock:
            store.imports.pop(key, None)
        raise
    # A single-argument starter returns its own project ID; keep the mapping accurate.
    if isinstance(started, str) and started:
        pid = started
        with store.lock:
            store.imports[key] = pid
    return dict(project=pid, existing=False, analyzing=True)


def reset_memory():
    """Drop cached per-directory state (used by tests)."""
    with _states_lock:
        _states.clear()
