"""ShuttleVision loopback-only application. Start with python3 -I server.py."""

import sys
import os
import threading
import webbrowser
import json
import re
import argparse
import uuid
import traceback
from pathlib import Path
from urllib.parse import unquote, urlsplit
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vision as v
import camera
import scoring
from runtime_paths import sha256_file

WEB = v.ROOT / "web"
QUALITY_LABEL = {"original": "原画质", "compact": "压缩画质"}
PORT = 8765
HOST = f"127.0.0.1:{PORT}"
status = {}
lock = threading.Lock()


def load(d):
    # Scoring inference is recomputed on read, so manual winners stay untouched.
    return v.review(json.loads((d / "analysis.json").read_text(encoding="utf8")))


import tracknet
import players
import shutil


def analyse_players(d, job):
    def report(p, text):
        status[job] = dict(percent=p, text=text)

    try:
        with lock:
            a = load(d)
            if not a["corners"]:
                raise ValueError("请先标定场地")
            report(2, "加载运动员姿态模型")
            raw = players.infer(d / "video.mp4", report, players.far_region(a), fps=a["fps"])
            out = players.build(a, raw, report)
            v.save(d / "players.json", out)
            report(100, "姿态分析完成")
    except Exception as e:
        traceback.print_exc()
        report(-1, "姿态分析失败：" + str(e)[:140])


def analyse(d, name, engine="opencv", source=None, quality="compact"):
    src = d / "input.mp4"
    dest = d / "video.mp4"

    def report(p, text):
        status[d.name] = dict(percent=p, text=text)

    try:
        with lock:
            if source:
                report(4, "保留原记录，复制回放和手工标注")
                out = load(source)
                if out.get("baseline") is not None:
                    out["points"] = out.pop("baseline")
                shutil.copyfile(source / "video.mp4", dest)
            else:
                fps = v.source_fps(src)
                report(2, f"生成{QUALITY_LABEL[quality]}回放副本 · {fps:g} fps")
                sha = sha256_file(src)
                v.normalize(src, dest, fps, quality)
                report(23, "检测运动目标")
                progress = (
                    (lambda n, text: report(23 + (n - 23) // 7, text))
                    if engine == "tracknet"
                    else report
                )
                out = v.detect(dest, progress)
            if engine == "tracknet":
                report(33, "加载 TrackNetV3 · 检查可用推理设备")
                tracknet.combine(out, tracknet.infer(dest, out["height"], report), dest)
            if source:
                report(91, "重新拟合三维轨迹")
                out["xyz"] = v.reconstruct(out, out["corners"]) if out["corners"] else []
                out["name"] = "TrackNetV3 · " + out["name"].removeprefix("TrackNetV3 · ")
            else:
                label = "TrackNetV3 · " + name if engine == "tracknet" else name
                out = v.finish(out, label, sha, report, quality)
            v.save(d / "analysis.json", out)
            report(100, "分析完成")
    except Exception:
        traceback.print_exc()
        report(
            -1,
            "分析失败，请检查启动窗口日志。"
            + ("可改用 OpenCV 快速模式。" if engine == "tracknet" else "请检查视频和可用空间。"),
        )
    finally:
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
        a["xyz"] = v.reconstruct(a, corners) if corners else []
        a["corners"] = corners
    rows = patch["rallies"]
    last = 0
    if not 0 < len(rows) <= 5000:
        raise ValueError("至少保留一个回合")
    for r in rows:
        if (
            not last <= r["start"] < r["end"] <= a["duration"] + 0.001
            or r["end"] - r["start"] < 0.1
        ):
            raise ValueError("回合不能重叠，且长度须大于 0.1 秒")
        last = r["end"]
        if r["winner"] not in ("A", "B", "-", "?", ""):
            raise ValueError("无效得分方")
        if r["land"] and (len(r["land"]) != 3 or not r["start"] <= r["land"][0] / a["fps"] <= last):
            raise ValueError("落点时间超出回合")
    if len(patch["initial"]) != 2 or not all(
        type(x) == int and 0 <= x <= 999 for x in patch["initial"]
    ):
        raise ValueError("请输入有效的初始分")
    a.update(
        initial=patch["initial"],
        doubles=bool(patch["doubles"]),
        rallies=rows,
        target=patch.get("target", a.get("target", 0)),
    )
    v.save(d / "analysis.json", v.review(a))
    return a


def export(d, overlay=False, selection=None):
    a = load(d)
    quality = v.QUALITY[a.get("quality", "compact")]
    clips = []
    src = d / "video.mp4"
    target = d / (
        "clips.mp4" if selection is not None else "highlight.mp4" if overlay else "rallies.mp4"
    )
    if selection is not None:
        if (
            not isinstance(selection, list)
            or not selection
            or not all(type(i) == int and 0 <= i < len(a["rallies"]) for i in selection)
        ):
            raise ValueError("请选择有效的回合")
        a["rallies"] = [a["rallies"][i] for i in sorted(set(selection))]
    # Each part starts on its own accurately decoded frame. Concatenate local names only.
    try:
        if overlay:
            from annotated import encode

            src = d / "overlay-temp.mp4"
            launches = []
            tracks = []
            floors = []
            pose_file = d / "players.json"
            if pose_file.is_file():
                from analysis import analyse as summarise

                pose = json.loads(pose_file.read_text(encoding="utf8"))
                report = summarise(a, pose)
                # report["players"] is 0 when the pose no longer matches the calibration.
                if report["players"]:
                    tracks = [{row[0]: row[4] for row in rows} for rows in pose["tracks"]]
                    floors = [{row[0]: row[1:3] for row in rows} for rows in pose["tracks"]]
                    launches = sorted(
                        (
                            (q["frame"], q["launch"], q["player"])
                            for r in report["rallies"]
                            for q in r["shots"]
                        ),
                        key=lambda q: q[0],
                    )
            encode(d / "video.mp4", src, a, launches, tracks, floors, quality["overlay"])
        for i, r in enumerate(a["rallies"]):
            name = d / f"part{i}.mp4"
            clips.append(name)
            v.ff(
                [
                    "-ss",
                    r["start"],
                    "-i",
                    src,
                    "-t",
                    r["end"] - r["start"],
                    "-c:v",
                    "libx264",
                    "-threads",
                    "4",
                    "-preset",
                    "veryfast",
                    "-crf",
                    quality["export"],
                    "-c:a",
                    "aac",
                    name,
                ]
            )
        listing = d / "clips.txt"
        listing.write_text("".join(f"file {p.name}\n" for p in clips), encoding="ascii")
        v.ff(
            [
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                listing,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                target,
            ]
        )
    finally:
        if src.name == "overlay-temp.mp4":
            src.unlink(missing_ok=True)
        for p in clips:
            p.unlink(missing_ok=True)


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

    def file(self, p):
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
            "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'",
        )
        self.send_header(
            "Content-Type",
            {
                "js": "application/javascript",
                "mp4": "video/mp4",
                "css": "text/css",
                "html": "text/html; charset=utf-8",
            }[p.suffix[1:]],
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

    def do_HEAD(self):
        path = urlsplit(self.path).path
        if self.headers.get("Host") != HOST:
            return self.send_error(403)
        match = re.fullmatch(r"/(sample|[0-9a-f]{32})/(video|rallies|highlight|clips)\.mp4", path)
        if not match:
            return self.send_error(404)
        self.file(v.DATA / match[1] / (match[2] + ".mp4"))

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
            return self.send_error(403)
        path = urlsplit(self.path).path
        try:
            if not post and path in (
                "/",
                "/app.js",
                "/court.js",
                "/players.js",
                "/insights.js",
                "/insights.css",
                "/app.css",
            ):
                return self.file(WEB / (path[1:] or "index.html"))
            if path == "/api" and not post:
                files = sorted(
                    v.DATA.glob("*/analysis.json"), key=lambda p: p.stat().st_mtime, reverse=True
                )
                library = []
                for file in files:
                    record = load(file.parent)
                    timeline = scoring.timeline(record)
                    library.append(
                        dict(
                            id=file.parent.name,
                            name=record["name"],
                            sha=record.get("sha"),
                            doubles=record.get("doubles"),
                            duration=record["duration"],
                            count=len(timeline),
                            score=timeline[-1]["after"] if timeline else None,
                        )
                    )
                return self.send(library)
            n = int(self.headers.get("Content-Length", "0"))
            if path == "/engines" and not post:
                return self.send(
                    {"tracknet": tracknet.MODEL.is_file(), "pose": players.MODEL.is_file()}
                )
            if path == "/upload" and post:
                engine = self.headers.get("X-Engine", "opencv")
                quality = self.headers.get("X-Quality", "compact")
                if engine not in ("tracknet", "opencv"):
                    raise ValueError("未知分析模式")
                if quality not in v.QUALITY:
                    raise ValueError("未知画质选项")
                if engine == "tracknet" and not tracknet.MODEL.is_file():
                    raise ValueError("缺少 TrackNet 模型")
                if not 32 < n < 20 * 1024**3:
                    raise ValueError("仅支持 20 GB 以内的 MP4 文件")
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
                status[d.name] = dict(percent=1, text="等待分析")
                threading.Thread(
                    target=analyse, args=(d, name, engine), kwargs={"quality": quality}, daemon=True
                ).start()
                return self.send(d.name)
            m = re.fullmatch(
                r"/(sample|[0-9a-f]{32})/(status|video\.mp4|rallies\.mp4|highlight\.mp4|analysis|edit|export|enhance|render|players|court|insights|montage|clips\.mp4)",
                path,
            )
            if not m:
                return self.send_error(404)
            d = v.DATA / m[1]
            op = m[2]
            if not post:
                if op == "status":
                    return self.send(status.get(d.name, dict(percent=-1, text="任务已中断")))
                if op == "insights":
                    from analysis import analyse as summarise

                    file = d / "players.json"
                    pose = json.loads(file.read_text(encoding="utf8")) if file.is_file() else None
                    return self.send(summarise(load(d), pose))
                if op == "players":
                    file = d / "players.json"
                    return self.send(
                        json.loads(file.read_text(encoding="utf8")) if file.is_file() else None
                    )
                if op == "analysis":
                    a = load(d)
                    a["timeline"] = scoring.timeline(a)
                    return self.send(a)
                if op == "court":
                    from urllib.parse import parse_qs

                    at = int(parse_qs(urlsplit(self.path).query).get("frame", ["0"])[0])
                    cap = v.capture(d / "video.mp4")
                    try:
                        cap.set(1, at)
                        ok, b = cap.read()
                        return self.send(camera.propose(b) if ok else None)
                    finally:
                        cap.release()
                if op.endswith(".mp4"):
                    return self.file(d / op)
            elif op == "players":
                if not load(d)["corners"]:
                    raise ValueError("请先标定球场")
                if not players.MODEL.is_file():
                    raise ValueError("缺少本地姿态模型")
                job = uuid.uuid4().hex
                status[job] = dict(percent=1, text="等待姿态分析")
                threading.Thread(target=analyse_players, args=(d, job), daemon=True).start()
                return self.send(job)
            elif op == "edit" and 0 < n <= 5000000:
                patch = json.loads(self.rfile.read(n))
                with lock:
                    return self.send(edit(d, patch))
            elif op == "enhance":
                if not (d / "analysis.json").is_file() or not tracknet.MODEL.is_file():
                    raise ValueError("回放或 TrackNet 模型不存在")
                new = v.DATA / uuid.uuid4().hex
                new.mkdir()
                status[new.name] = dict(percent=1, text="等待 TrackNet 分析")
                threading.Thread(target=analyse, args=(new, "", "tracknet", d), daemon=True).start()
                return self.send(new.name)
            elif op == "montage" and 0 < n < 50000:
                selection = json.loads(self.rfile.read(n))
                if not isinstance(selection, list):
                    raise ValueError("需要回合编号")
                with lock:
                    export(d, selection=selection)
                return self.send(True)
            elif op in ("export", "render"):
                with lock:
                    export(d, op == "render")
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
