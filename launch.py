"""ShuttleVision: local environment setup, diagnostics and cross-platform startup."""

import argparse
import os
import platform
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def runtime_python():
    """The interpreter shipped inside a portable package (absent in a source checkout)."""
    from shuttle.runtime_paths import bundled_runtime

    return bundled_runtime(ROOT)


def venv_python():
    return ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def active_venv():
    """The project-local environment when it exists; portable packages install no venv."""
    py = venv_python()
    return py if py.is_file() else None


def project_python():
    """Interpreter that owns the project's dependencies: .venv, else the portable runtime."""
    return active_venv() or runtime_python()


def setup():
    py = project_python()
    if runtime_python() is None or active_venv() is not None:
        if py is None:
            venv = ROOT / ".venv"
            if venv.exists():
                raise SystemExit("已有 .venv 不适用于此系统。请先将它移走，再执行 --setup。")
            subprocess.run([sys.executable, "-I", "-m", "venv", str(venv)], check=True)
            py = venv_python()
        subprocess.run(
            [
                str(py),
                "-I",
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "-r",
                str(ROOT / "requirements.txt"),
            ],
            check=True,
        )
        # onnx is a build-time dependency for the TrackNet/InpaintNet graph conversion.
        subprocess.run(
            [str(py), "-I", "-m", "pip", "install", "onnx==1.23.2"],
            check=True,
        )
    # Portable packages already ship dependencies; --setup only refreshes model weights.
    from shuttle.setup import fetch_models

    fetch_models.fetch_all(print)
    return subprocess.call([str(py), "-I", "-X", "utf8", str(ROOT / "launch.py"), "--check"])


def diagnostics(v):
    from shuttle.engines import players, tracknet
    from shuttle import __version__
    import scipy

    print(f"ShuttleVision {__version__}")
    print(f"{platform.system()} {platform.machine()} | Python {platform.python_version()}")
    if v.DATA != v.ROOT / "data" and not os.getenv("SHUTTLE_DATA"):
        print(f"项目目录不可写或已自定义，数据目录: {v.DATA}")
    print(f"OpenCV {v.cv.__version__} | NumPy {v.np.__version__} | SciPy {scipy.__version__}")
    print("FFmpeg:", v.FF, "\nData:", v.DATA, "\nModels:", v.MODELS)
    # Exercise the same media path as real uploads, without personal videos.
    with tempfile.TemporaryDirectory(dir=v.DATA, prefix="测试 clip ") as folder:
        src = Path(folder) / "输入.mp4"
        dest = Path(folder) / "回放.mp4"
        v.ff(
            [
                "-f",
                "lavfi",
                "-i",
                "color=size=160x90:rate=30:duration=0.3",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=44100:cl=stereo",
                "-shortest",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                src,
            ]
        )
        v.normalize(src, dest, denoise=True)
        cap = v.capture(dest)
        try:
            ok, frame = cap.read()
            if not ok or frame.shape[:2] != (720, 1280):
                raise RuntimeError("无法解码 720p MP4")
        finally:
            cap.release()
    print("H.264 / AAC encode + denoise + MP4 decode: OK")
    for name, path, digest, shape, expected in [
        ("TrackNetV3", tracknet.MODEL, tracknet.DIGEST, (1, 32, 288, 512), (1, 8, 288, 512)),
        ("YOLOv8n-Pose", players.MODEL, players.SHA, (1, 3, 640, 640), (1, 56, 8400)),
    ]:
        if not path.is_file():
            print(f"{name}: not installed (optional)")
            continue
        net = v.load_net(path, digest)
        net.setInput(v.np.zeros(shape, dtype=v.np.float32))
        pred = net.forward()
        if pred.shape != expected or not v.np.isfinite(pred).all():
            raise RuntimeError(f"{name} 推理自检失败")
        print(f"{name} {net.backend} inference: OK")
        del net, pred
    try:
        from shuttle.engines import huji_engine
        if all(huji_engine.available(kind) for kind in huji_engine.KINDS):
            huji_engine.verify_models()
            for kind in huji_engine.KINDS:
                probs = huji_engine.self_check(kind)
                if not v.np.isfinite(probs).all():
                    raise RuntimeError("Huji 推理自检失败")
            print("Huji YOLO11n-cls (单打/双打) ncnn inference: OK")
        else:
            print("Huji 回合分类器: not installed (optional)")
    except Exception as exc:
        print("Huji 回合分类器: " + str(exc)[:100])
    if tracknet.INPAINT_MODEL.is_file():
        run = tracknet.inpaint_net()
        if run is None:
            raise RuntimeError("InpaintNet 自检失败")
        out = run(v.np.zeros((1, 3, 16), dtype=v.np.float32))
        if out.shape[:2] != (1, 2) or not v.np.isfinite(out).all():
            raise RuntimeError("InpaintNet 推理自检失败")
        print("InpaintNet (轨迹补全) inference: OK")
    else:
        print("InpaintNet: not installed (optional)")
    return 0


def main():
    if sys.version_info < (3, 10):
        raise SystemExit("需要 Python 3.10 或更高版本，推荐 3.12。")
    parser = argparse.ArgumentParser(description="ShuttleVision local launcher")
    commands = parser.add_mutually_exclusive_group()
    commands.add_argument(
        "--setup", action="store_true", help="Create .venv and install dependencies"
    )
    commands.add_argument(
        "--check", action="store_true", help="Test codecs and installed models, then exit"
    )
    commands.add_argument(
        "--upload-models", action="store_true", help="Upload local model weights to OSS"
    )
    commands.add_argument(
        "--download-models", action="store_true", help="Download model weights from OSS"
    )
    parser.add_argument("--port", type=int, default=os.getenv("SHUTTLE_PORT", "8765"))
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--version", action="store_true", help="Print version and exit")
    args = parser.parse_args()
    if args.version:
        from shuttle import __version__

        print(f"ShuttleVision {__version__}")
        return 0
    target = project_python()
    if target is not None and Path(sys.executable).resolve() != target.resolve():
        return subprocess.call([str(target), "-I", "-X", "utf8", str(ROOT / "launch.py"), *sys.argv[1:]])
    if args.setup:
        return setup()
    if args.upload_models or args.download_models:
        from shuttle.setup import model_store

        try:
            if args.upload_models:
                model_store.upload_models(print)
                return 0
            if not model_store.download_models(print):
                print("未配置 OSS 模型仓库；请设置 SHUTTLE_OSS_* 或 local.json 的 oss 配置", file=sys.stderr)
                return 2
            return 0
        except Exception as exc:
            label = "上传" if args.upload_models else "下载"
            print(f"OSS {label}失败：{exc}", file=sys.stderr)
            return 1
    try:
        from shuttle.core import vision as v
    except ImportError as exc:
        raise SystemExit(f"依赖加载失败：{exc}。请先执行启动脚本的 --setup。") from exc
    if not v.FF or not os.access(v.FF, os.X_OK):
        raise SystemExit(
            "未找到可执行 FFmpeg。请运行 --setup 或设置 SHUTTLE_FFMPEG 为程序的完整路径。"
        )
    if args.check:
        return diagnostics(v)
    from shuttle import server

    server.main(args)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr.decode("utf-8", errors="replace")[-1200:], file=sys.stderr)
        raise SystemExit(f"命令执行失败：{exc.cmd[0]} (exit {exc.returncode})") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"ShuttleVision: {exc}") from exc
