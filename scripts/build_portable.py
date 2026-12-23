"""Build self-contained ShuttleVision desktop packages for each target platform.

Run from a source checkout that has run ``--setup`` once (so ``models/`` holds the
converted weights):

    python -I scripts/build_portable.py --platform win-x64
    python -I scripts/build_portable.py --all
    python -I scripts/build_portable.py --all --upload gh-releases

Each archive contains a relocatable Python runtime, every wheel (including the
OpenVINO and ONNX Runtime acceleration backends for CPU/GPU/NPU), FFmpeg, the
model weights, the application sources and the start scripts. The result runs on
a machine with no Python installed and no network connection.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.12"
WHEEL_TAGS = {
    "win-x64": ("win_amd64", "cp312"),
    "mac-x64": ("macosx_13_0_x86_64", "cp312"),
    "mac-arm64": ("macosx_14_0_arm64", "cp312"),
    "linux-x64": ("manylinux_2_28_x86_64", "cp312"),
}
# Relocatable CPython distributions.
#   windows-python: the official python.org "amd64.zip" full layout (python.exe at root).
#   pbs: astral-sh/python-build-standalone install_only_stripped (python/ prefix).
RUNTIMES = {
    "win-x64": (
        "zip",
        "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.zip",
        "8649692de846c56a7189d6dae5c322ab20deb1b5908b6f39426b62a36f39415d",
    ),
    "mac-x64": (
        "pbs",
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
        "cpython-3.12.16%2B20261215-x86_64-apple-darwin-install_only_stripped.tar.gz",
        "c6383b7e07bfda82bde259e716b1a66b57e794601bc883c4a60a14d5685fa995",
    ),
    "mac-arm64": (
        "pbs",
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
        "cpython-3.12.16%2B20261215-aarch64-apple-darwin-install_only_stripped.tar.gz",
        "608715a9847420a9928bdf8d2fb8138b85fdd688880a5f957c25513160597255",
    ),
    "linux-x64": (
        "pbs",
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
        "cpython-3.12.16%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
        "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad",
    ),
}
PLATFORMS = tuple(RUNTIMES)
APP_FILES = [
    "launch.py",
    "requirements.txt",
    "Start.cmd",
    "Start.command",
    "start.sh",
    "README.md",
]
APP_DIRS = ["shuttle", "web"]
# Every model file verifies its SHA-256 at runtime (engines constants or sidecar).
REQUIRED_MODEL_FILES = [
    "tracknet3_cpu.onnx",
    "yolov8n-pose/model.onnx",
    "huji/singles/model.ncnn.param",
    "huji/singles/model.ncnn.bin",
    "huji/singles/metadata.yaml",
    "huji/doubles/model.ncnn.param",
    "huji/doubles/model.ncnn.bin",
    "huji/doubles/metadata.yaml",
]
# Optional: only converted when torch is installed during --setup; the app runs fine without it.
OPTIONAL_MODEL_FILES = [
    "inpaintnet_cpu.onnx",
    "inpaintnet.sha256",
]
THIRD_PARTY_NOTICES = """\
ShuttleVision bundles the following model weights and runtime components.
Review each license before redistribution or commercial use:

- Huji Algorithm badminton/singles and badminton/doubles NCNN classifiers
  https://github.com/hhoao/huji-algorithm — model metadata states AGPL-3.0.
- YOLOv8n-Pose (Xenova/yolov8n-pose ONNX export)
  https://huggingface.co/Xenova/yolov8n-pose — AGPL-3.0 (Ultralytics).
- TrackNetV3 (jinergenkai ONNX export, converted to CPU graph)
  https://github.com/qaz812345/TrackNetV3 — MIT.
- Python runtime: python-build-standalone / python.org — PSF license.
- FFmpeg via imageio-ffmpeg (libx264/AAC build) — GPL/LGPL as bundled.
- OpenVINO runtime (Intel) — Apache-2.0.
- ONNX Runtime, OpenCV, NumPy, SciPy, ImageIO, NCNN — respective licenses.

Source code: https://github.com/yooongchun/ShuttleVision
"""
QUICK_START = """\
ShuttleVision 使用说明
======================

1. 解压整个文件夹到任意可写位置（路径可以包含中文，建议不要只读目录）。
2. 双击对应平台的启动脚本：
   - Windows: Start.cmd
   - macOS:   Start.command（首次若被系统拦截：右键 → 打开）
   - Linux:   ./start.sh
3. 浏览器会自动打开 http://127.0.0.1:8765/ 。保持终端窗口开启，按 Ctrl+C 或关闭窗口停止服务。

无需安装 Python 或任何依赖：运行时、加速后端（OpenVINO / ONNX Runtime）、
FFmpeg 与模型权重都已包含在包内，分析过程完全离线。
项目数据默认保存在同级 data/ 目录；若程序目录不可写，会自动改存到用户目录。

可选参数：
  Start.cmd --port 8766       指定端口
  Start.cmd --no-browser      不自动打开浏览器
  Start.cmd --check           环境与模型自检
  Start.cmd --version         查看版本
"""


def _sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _download(url, dest, sha):
    if dest.is_file() and _sha256(dest) == sha:
        print(f"cached {dest.name}")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "ShuttleVision-build/1.0"})
    print(f"download {url}")
    with urllib.request.urlopen(req, timeout=600) as resp, tmp.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    if _sha256(tmp) != sha:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"checksum mismatch: {url}")
    tmp.replace(dest)
    return dest


def _extract_runtime(platform_key, cache, runtime_dir):
    kind, url, sha = RUNTIMES[platform_key]
    archive = _download(url, cache / Path(url).name.replace("%2B", "_"), sha)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    if kind == "zip":
        with zipfile.ZipFile(archive) as z:
            z.extractall(runtime_dir)
    else:
        with tarfile.open(archive) as tar:
            members = []
            for member in tar.getmembers():
                parts = member.name.lstrip("/").split("/")
                member.name = "/".join(parts[1:])  # drop the leading python/ prefix
                if member.name:
                    members.append(member)
            tar.extractall(runtime_dir, members=members, filter="tar")
    # An extracted tarball keeps modes; make sure the interpreter and shared libs are usable.
    if not platform_key.startswith("win"):
        for path in runtime_dir.rglob("*"):
            if path.is_file() and (
                path.suffix in (".so", ".dylib") or path.suffix.split(".")[1:2] == ["so"]
                or path.parent.name in ("bin", "lib")
            ):
                path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
            elif path.is_dir():
                path.chmod(path.stat().st_mode | stat.S_IRUSR | stat.S_IXUSR)
    # Drop material never needed at runtime (saves ~100 MB unpacked).
    for name in ("Doc", "include", "libs", "tcl", "Tools", "Scripts"):
        target = runtime_dir / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    stdlib = [runtime_dir / "Lib"] if platform_key.startswith("win") else list(runtime_dir.glob("lib/python3.*"))
    for base in stdlib:
        if not base.is_dir():
            continue
        for name in ("idlelib", "tkinter", "turtledemo", "test", "ensurepip", "venv", "lib2to3",
                     "pydoc_data", "distutils", "site-packages/pip", "site-packages/setuptools"):
            shutil.rmtree(base / name, ignore_errors=True)
    # Remove bytecode caches generated by the builder; python regenerates what it needs.
    for target in list(runtime_dir.rglob("__pycache__")):
        shutil.rmtree(target, ignore_errors=True)
    for target in runtime_dir.rglob("*.pdb"):
        target.unlink(missing_ok=True)
    return archive


def _site_packages(runtime_dir, platform_key):
    if platform_key.startswith("win"):
        return runtime_dir / "Lib" / "site-packages"
    return runtime_dir / "lib" / f"python{PYTHON_VERSION}" / "site-packages"


def _install_wheels(runtime_dir, platform_key, requirements):
    tag, abi = WHEEL_TAGS[platform_key]
    site = _site_packages(runtime_dir, platform_key)
    site.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            sys.executable, "-I", "-m", "pip", "install",
            "--target", str(site),
            "--platform", tag, "--python-version", PYTHON_VERSION,
            "--implementation", "cp", "--abi", abi,
            "--only-binary=:all:", "--no-compile",
            "-r", str(requirements),
        ],
        check=True,
    )
    # Console-script shims from wheels are created under runtime/Scripts or runtime/bin
    # and hard-code the builder's interpreter path; the runtime directory cleanup drops them.
    return site


def _copy_ffmpeg(stage, site, platform_key):
    """Place the target platform's FFmpeg binary where runtime_paths looks first."""
    binaries = site / "imageio_ffmpeg" / "binaries"
    matches = [p for p in binaries.glob("ffmpeg-*") if p.is_file()] if binaries.is_dir() else []
    if not matches:
        fallback = ROOT / "tools" / "encoder" / ("ffmpeg.exe" if platform_key.startswith("win") else "ffmpeg")
        if not fallback.is_file():
            raise FileNotFoundError("FFmpeg binary missing from imageio-ffmpeg wheel and tools/encoder")
        matches = [fallback]
    exe = "ffmpeg.exe" if platform_key.startswith("win") else "ffmpeg"
    dest = stage / "tools" / "encoder" / exe
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(matches[0], dest)
    if not platform_key.startswith("win"):
        dest.chmod(0o755)


def _copy_models(stage):
    dest_root = stage / "models"
    for rel in REQUIRED_MODEL_FILES:
        src = ROOT / "models" / rel
        if not src.is_file():
            raise FileNotFoundError(f"missing model file: {src} (run --setup once)")
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
    for rel in OPTIONAL_MODEL_FILES:
        src = ROOT / "models" / rel
        if not src.is_file():
            print(f"warning: optional model file missing: {src}")
            continue
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)


def _copy_app(stage):
    for name in APP_FILES:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, stage / name)
    for name in APP_DIRS:
        shutil.copytree(
            ROOT / name, stage / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache"),
        )
    for script in ("start.sh", "Start.command"):
        target = stage / script
        if target.is_file():
            target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
            target.chmod(0o755)
    (stage / "THIRD_PARTY_NOTICES.md").write_text(THIRD_PARTY_NOTICES, encoding="utf8")
    (stage / "QUICK_START.txt").write_text(QUICK_START, encoding="utf8")
    (stage / "data").mkdir(exist_ok=True)


def _archive(stage, out_path, platform_key):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if platform_key.startswith("win"):
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(stage.parent).as_posix())
    else:
        with tarfile.open(out_path, "w:gz", compresslevel=6) as tar:
            # Preserve the executable bits and symlinks of the runtime and scripts.
            tar.add(stage, arcname=stage.name)
    return out_path


def _host_key():
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        return "win-x64"
    if system == "darwin":
        return "mac-arm64" if machine in ("arm64", "aarch64") else "mac-x64"
    if system == "linux":
        return "linux-x64"
    return ""


def _verify_stage(stage, platform_key):
    """Run the package's own self-check when the package matches the build host."""
    if platform_key != _host_key():
        print(f"skip self-check: {platform_key} package cannot run on {platform.system()}")
        return
    env = dict(os.environ)
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "SHUTTLE_PYTHON", "RALLY_TOOLS",
                "SHUTTLE_DATA", "SHUTTLE_MODELS", "SHUTTLE_FFMPEG", "SHUTTLE_DEVICE"):
        env.pop(key, None)
    if platform_key.startswith("win"):
        cmd = ["cmd", "/c", "call", str(stage / "Start.cmd"), "--check", "--no-browser"]
    else:
        cmd = ["/bin/sh", str(stage / "start.sh"), "--check", "--no-browser"]
    print(f"self-check: {' '.join(cmd)}")
    subprocess.run(cmd, cwd=str(stage), env=env, check=True)
    # Remove anything the self-check wrote so the package starts pristine.
    data = stage / "data"
    if data.is_dir():
        for item in data.iterdir():
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)


def build(platform_key, version, out_dir, cache_dir, verify=True):
    tag, _ = WHEEL_TAGS[platform_key]
    requirements = ROOT / "requirements.txt"
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ShuttleVision stage ") as tmp:
        stage = Path(tmp) / f"ShuttleVision-{version}-{platform_key}"
        stage.mkdir(parents=True)
        _extract_runtime(platform_key, cache_dir, stage / "runtime")
        site = _install_wheels(stage / "runtime", platform_key, requirements)
        _copy_ffmpeg(stage, site, platform_key)
        _copy_models(stage)
        _copy_app(stage)
        manifest = {
            "version": version,
            "platform": platform_key,
            "python": PYTHON_VERSION,
            "built": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "accelerators": ["openvino", "onnxruntime"],
            "networkRequired": False,
        }
        (stage / "VERSION.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf8")
        if verify:
            _verify_stage(stage, platform_key)
        suffix = ".zip" if platform_key.startswith("win") else ".tar.gz"
        archive = out_dir / f"ShuttleVision-{version}-{platform_key}{suffix}"
        _archive(stage, archive, platform_key)
        digest = _sha256(archive)
        (out_dir / (archive.name + ".sha256")).write_text(f"{digest}  {archive.name}\n", encoding="utf8")
        print(f"built {archive.name} ({archive.stat().st_size / 1e6:.1f} MB) sha256={digest}")
        return archive


def upload_github_release(version, archives):
    """Create or update a GitHub release with the ``gh`` CLI (requires gh auth)."""
    tag = f"v{version}"
    if subprocess.run(["gh", "release", "view", tag], capture_output=True).returncode != 0:
        subprocess.run(
            [
                "gh", "release", "create", tag,
                "--title", f"ShuttleVision {version}",
                "--notes",
                "自包含桌面便携包：下载、解压、双击启动，无需安装 Python 或联网。\n"
                "Self-contained desktop packages: download, extract, double-click. No Python required.",
            ],
            check=True,
        )
    files = []
    for archive in archives:
        files += [str(archive), str(archive) + ".sha256"]
    subprocess.run(["gh", "release", "upload", tag, *files, "--clobber"], check=True)


def main():
    parser = argparse.ArgumentParser(description="Build portable ShuttleVision packages")
    parser.add_argument("--version", default=None, help="release version (default: shuttle.__version__)")
    parser.add_argument("--platform", choices=PLATFORMS, help="target platform key")
    parser.add_argument("--all", action="store_true", help="build every platform")
    parser.add_argument("--out", default=str(ROOT / "dist"), help="output directory")
    parser.add_argument("--cache", default=str(ROOT / ".build-cache"), help="download cache directory")
    parser.add_argument("--no-verify", action="store_true", help="skip the built-in --check run")
    parser.add_argument("--upload", choices=["none", "gh-releases"], default="none")
    args = parser.parse_args()
    if not args.all and not args.platform:
        parser.error("specify --platform or --all")
    sys.path.insert(0, str(ROOT))
    from shuttle import __version__

    version = args.version or __version__
    targets = PLATFORMS if args.all else (args.platform,)
    archives = [
        build(target, version, Path(args.out), Path(args.cache), verify=not args.no_verify)
        for target in targets
    ]
    if args.upload == "gh-releases":
        upload_github_release(version, archives)


if __name__ == "__main__":
    main()
