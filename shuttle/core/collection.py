"""Ordered collections of rallies from multiple source projects."""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

COLLECTION_FILE = "collection.json"
ID_RE = re.compile(r"[0-9a-f]{32}")
PROJECT_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
NAME_MAX = 80


def collection_id():
    return uuid.uuid4().hex


def collection_path(d):
    return Path(d) / COLLECTION_FILE


def valid_id(value):
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def valid_project(value):
    return isinstance(value, str) and bool(PROJECT_RE.fullmatch(value))


def normalize_name(value, fallback="未命名合集"):
    if not isinstance(value, str):
        value = ""
    value = " ".join(value.strip().split())
    if not value:
        value = fallback
    return value[:NAME_MAX]


def load_collection(d):
    file = Path(d) / COLLECTION_FILE
    if not file.is_file():
        return None
    try:
        data = json.loads(file.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    items = []
    for item in data.get("items", []):
        if not isinstance(item, dict):
            continue
        project, uid = item.get("project"), item.get("rally")
        if not valid_project(project) or not isinstance(uid, str) or not uid:
            continue
        aliases = item.get("aliases")
        if isinstance(aliases, list):
            aliases = [str(a) for a in aliases if isinstance(a, str) and a]
        else:
            aliases = []
        items.append(dict(uid=str(item.get("uid") or uuid.uuid4().hex), project=project,
                          rally=uid, aliases=aliases))
    return dict(id=Path(d).name, name=normalize_name(data.get("name")),
                items=items, created=data.get("created", time.time()),
                updated=data.get("updated", time.time()))


def save_collection(d, data):
    items = []
    seen = set()
    for item in data.get("items", []):
        if not isinstance(item, dict):
            continue
        project, rally = item.get("project"), item.get("rally")
        if not valid_project(project) or not isinstance(rally, str) or not rally:
            raise ValueError("合集条目无效")
        uid = str(item.get("uid") or uuid.uuid4().hex)
        if uid in seen:
            uid = uuid.uuid4().hex
        seen.add(uid)
        aliases = item.get("aliases")
        aliases = [str(a) for a in aliases if isinstance(a, str) and a] if isinstance(aliases, list) else []
        items.append(dict(uid=uid, project=project, rally=rally, aliases=aliases))
    out = dict(name=normalize_name(data.get("name")), items=items,
               created=data.get("created", time.time()),
               updated=data.get("updated", time.time()))
    Path(d).mkdir(parents=True, exist_ok=True)
    tmp = collection_path(d).with_suffix(".writing")
    tmp.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf8")
    tmp.replace(collection_path(d))
    return dict(id=Path(d).name, **out)


def resolve_rally(info, item):
    """Find the referenced rally in a project, tolerating split/merge edits."""
    rows = info.get("rallies", [])
    wanted = item.get("rally")
    aliases = item.get("aliases") or []
    for r in rows:
        if r.get("uid") == wanted:
            return r
    for alias in aliases:
        for r in rows:
            if r.get("uid") == alias:
                return r
    return None


def summary(collection, projects):
    """Attach project names, rally descriptions and source availability."""
    items = []
    total = 0.0
    for item in collection.get("items", []):
        info = projects.get(item["project"])
        if info is None:
            items.append(dict(item, projectName=item["project"][:8], start=None, end=None,
                              duration=None, exists=False, reason="源项目不存在"))
            continue
        rally = resolve_rally(info, item)
        if rally is None:
            items.append(dict(item, projectName=info.get("name") or item["project"][:8],
                              start=None, end=None, duration=None, exists=False,
                              reason="回合已被拆分或删除"))
            continue
        duration = round(float(rally["end"]) - float(rally["start"]), 3)
        total += duration
        items.append(dict(item, projectName=info.get("name") or item["project"][:8],
                          start=rally["start"], end=rally["end"], duration=duration,
                          exists=True, reason=""))
    return dict(collection, items=items, duration=round(total, 3))
