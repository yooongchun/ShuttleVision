"""Download and convert the optional model weights during ``--setup``.

Every step is idempotent and network or dependency failures are reported but
never abort the setup. Downloads are pinned by SHA-256 to the exact weights the
rest of the code expects; the InpaintNet conversion writes its own digest
sidecar so the runtime can verify it independently.
"""

import hashlib
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from ..runtime_paths import ROOT, MODELS

TRACKNET_URL = (
    "https://huggingface.co/jinergenkai/badminton-analysis-web/resolve/"
    "515201bcb68baa2ad76bbcf0c1aed59908b8e916/tracknet3_fp16.onnx"
)
TRACKNET_SHA = "248dc95209cb7d7b6951d9c43221d4725d17034543930cecb555ac926f9cc491"
YOLO_URL = "https://huggingface.co/Xenova/yolov8n-pose/resolve/main/onnx/model.onnx"
YOLO_SHA = "04f6d2416266f2aba6c5ba8b26de33ed9eba3279f972ac02e33f9f1366547586"
HUJI_DIR = MODELS / "huji"
HUJI_URL = "https://raw.githubusercontent.com/hhoao/huji-algorithm/main/src/resources/ncnn_models/badminton/"
HUJI_FILES = {
    "singles/model.ncnn.param": "69a014f1925f07d482f7b2e037b49eea21c4ee86f8851ee1d15389088494a1a6",
    "singles/model.ncnn.bin": "34a58a11762e1575d94d93807a16fc7056c342b6b8a0867b61ffbede0c75d358",
    "singles/metadata.yaml": "ef3fb0da08bd38aa523dd9fa85d3550bce2dd0c3c56afe705effc0f90ce579d1",
    "doubles/model.ncnn.param": "69a014f1925f07d482f7b2e037b49eea21c4ee86f8851ee1d15389088494a1a6",
    "doubles/model.ncnn.bin": "cdd8a49a12a745a9c80a05c3ddfa655821acca51985889663f519b901dc89506",
    "doubles/metadata.yaml": "9c8d755938c2130ddae4fb5f4a29583af53c27b7e29641f011fcdc76d906bcf9",
}
INPAINT_DRIVE_ID = "1CfzE87a0f6LhBp0kniSl1-89zaLCZ8cA"

_UA = {"User-Agent": "ShuttleVision/1.0 (local setup)"}


def _venv_python():
    exe = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    return ROOT / ".venv" / exe


def _venv_has(module):
    py = _venv_python()
    if not py.is_file():
        return False
    return (
        subprocess.run([str(py), "-I", "-c", f"import {module}"], capture_output=True).returncode == 0
    )


def _sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _download(url, dest, sha=None, report=lambda s: None):
    if dest.is_file() and (sha is None or _sha256(dest) == sha):
        report(f"已存在: {dest.name}")
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    report(f"下载 {dest.name} ...")
    req = urllib.request.Request(url, headers=_UA)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as out:
            shutil.copyfileobj(resp, out)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        report(f"  下载失败: {exc}")
        return False
    if sha is not None and _sha256(tmp) != sha:
        tmp.unlink(missing_ok=True)
        report(f"  SHA-256 校验失败，已删除 {dest.name}")
        return False
    tmp.replace(dest)
    return True


def _is_html(path):
    """True when the file starts like an HTML page (e.g. a Google block page)."""
    try:
        with path.open("rb") as f:
            head = f.read(64).lstrip().lower()
        return head.startswith(b"<!doctype") or head.startswith(b"<html")
    except OSError:
        return True


def _download_drive(file_id, dest, report=lambda s: None):
    """Google Drive download, handling the virus-scan warning form.

    Large files return an HTML confirmation page whose ``<form method="get">``
    points at ``drive.usercontent.google.com`` and carries ``id``, ``export``,
    ``confirm`` and ``uuid`` fields. We parse that form and GET its action URL,
    then reject any result that is still HTML (blocked) rather than a zip.
    """
    if dest.is_file() and not _is_html(dest):
        report(f"已存在: {dest.name}")
        return True
    import http.cookiejar

    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    opener.addheaders = [("User-Agent", "Mozilla/5.0")]
    base = f"https://drive.google.com/uc?export=download&id={file_id}"
    try:
        with opener.open(base, timeout=60) as resp:
            body = resp.read()
    except Exception as exc:
        report(f"  下载失败: {exc}")
        return False
    action = None
    fields = {}
    fm = re.search(rb'<form[^>]*\baction="([^"]+)"', body)
    if fm:
        action = fm.group(1).decode()
    for tag in re.findall(rb"<input[^>]*>", body):
        nm = re.search(rb'\bname="([^"]*)"', tag)
        vl = re.search(rb'\bvalue="([^"]*)"', tag)
        if nm:
            fields[nm.group(1).decode()] = vl.group(1).decode() if vl else ""
    if action and "confirm" in fields:
        qs = urllib.parse.urlencode(
            {k: fields[k] for k in ("id", "export", "confirm", "uuid") if k in fields}
        )
        url = f"{action}?{qs}"
    else:
        m = re.search(rb'name="confirm"\s+value="([^"]+)"', body) or re.search(
            rb"confirm=([0-9A-Za-z_-]+)", body
        )
        url = base + (f"&confirm={urllib.parse.quote(m.group(1).decode())}" if m else "")
    tmp = dest.with_suffix(dest.suffix + ".part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    report(f"下载 {dest.name} ...")
    try:
        with opener.open(url, timeout=60) as resp, tmp.open("wb") as out:
            shutil.copyfileobj(resp, out)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        report(f"  下载失败: {exc}")
        return False
    if tmp.stat().st_size < 1024 or _is_html(tmp):
        tmp.unlink(missing_ok=True)
        report("  下载结果不是有效压缩包，疑似被 Google 拦截，请手动下载 TrackNetV3_ckpts.zip")
        return False
    tmp.replace(dest)
    return True


def _run(py, *args, report):
    try:
        subprocess.run([str(py), "-I", *map(str, args)], check=True, capture_output=True, text=True)
        return True
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or str(exc)).strip().splitlines()
        report("  转换失败: " + (detail[-1] if detail else str(exc)))
        return False
    except OSError as exc:
        report(f"  无法启动 Python: {exc}")
        return False


def ensure_tracknet(report=lambda s: None):
    if (MODELS / "tracknet3_cpu.onnx").is_file():
        report("TrackNetV3: 已安装")
        return True
    src = MODELS / "source" / "tracknet3_fp16.onnx"
    if not _download(TRACKNET_URL, src, TRACKNET_SHA, report):
        return False
    py = _venv_python()
    if not py.is_file() or not _venv_has("onnx"):
        report("  缺少 onnx，无法转换。请先安装: pip install onnx==1.23.2")
        return False
    report("转换 TrackNetV3 ONNX ...")
    ok = _run(py, ROOT / "shuttle" / "setup" / "prepare_model.py", src, report=report)
    if ok:
        report("TrackNetV3: OK")
    return ok


def ensure_yolo(report=lambda s: None):
    dest = MODELS / "yolov8n-pose" / "model.onnx"
    if dest.is_file() and _sha256(dest) == YOLO_SHA:
        report("YOLOv8n-Pose: 已安装")
        return True
    if not _download(YOLO_URL, dest, YOLO_SHA, report):
        return False
    report("YOLOv8n-Pose: OK")
    return True


def ensure_huji(report=lambda s: None):
    """Download the small AGPL-3.0 Huji YOLO11n-cls badminton classifiers."""
    if all((HUJI_DIR / name).is_file() and _sha256(HUJI_DIR / name) == digest
           for name, digest in HUJI_FILES.items()):
        report("Huji 回合分类器: 已安装")
        return True
    try:
        from ..runtime_paths import WORK
        if (WORK / "ncnn").is_dir() and not _venv_has("ncnn"):
            report("  ncnn 本地目录可用，但 --check 建议在 .venv 安装 ncnn")
    except Exception:
        pass
    ok = True
    for name, digest in HUJI_FILES.items():
        dest = HUJI_DIR / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not _download(HUJI_URL + name, dest, digest, report):
            ok = False
    report("Huji 回合分类器: OK" if ok else "Huji 回合分类器: 下载不完整，可稍后重试")
    return ok


def ensure_inpaintnet(report=lambda s: None):
    if (MODELS / "inpaintnet_cpu.onnx").is_file():
        report("InpaintNet (轨迹补全): 已安装")
        return True
    py = _venv_python()
    if not py.is_file() or not _venv_has("torch"):
        report(
            "InpaintNet (轨迹补全): 需要 PyTorch 才能从 .pt 转换。"
            "跳过；可稍后 `pip install torch` 再运行 shuttle/setup/prepare_inpaint.py。"
        )
        return False
    pt = MODELS / "source" / "InpaintNet_best.pt"
    if not pt.is_file():
        archive = MODELS / "source" / "TrackNetV3_ckpts.zip"
        if not _download_drive(INPAINT_DRIVE_ID, archive, report):
            return False
        report("解压 TrackNetV3_ckpts.zip ...")
        try:
            with zipfile.ZipFile(archive) as z:
                member = next(
                    (n for n in z.namelist() if n.endswith("InpaintNet_best.pt")), None
                )
                if not member:
                    report("  压缩包中找不到 InpaintNet_best.pt")
                    return False
                with z.open(member) as src, pt.open("wb") as out:
                    shutil.copyfileobj(src, out)
        except (zipfile.BadZipFile, OSError) as exc:
            report(f"  解压失败: {exc}")
            return False
    report("转换 InpaintNet ONNX ...")
    ok = _run(py, ROOT / "shuttle" / "setup" / "prepare_inpaint.py", pt, report=report)
    if ok:
        report("InpaintNet (轨迹补全): OK")
    return ok


def fetch_all(report=lambda s: None):
    """Download and convert every optional model; never raises on network errors."""
    report("=== 可选模型 ===")
    try:
        from . import model_store

        used = model_store.download_models(report)
    except Exception as exc:
        used = False
        report(f"OSS 模型仓库不可用，改用上游下载：{exc}")
    if used:
        report("使用 OSS 已同步的模型文件，跳过上游下载")
        # Conversion outputs are part of the OSS manifest. Keep these calls for
        # idempotent verification and legacy local caches.
    ensure_tracknet(report)
    ensure_yolo(report)
    ensure_huji(report)
    ensure_inpaintnet(report)
