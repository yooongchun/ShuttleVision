"""Portable, recording-free tests for native installations and the browser API."""

from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle import runtime_paths as paths
from shuttle import server
from shuttle.core import media, vision as v


class Paths(unittest.TestCase):
    def test_relative_to_project_not_shell(self):
        self.assertEqual(paths.project_path("录像/test"), paths.ROOT / "录像/test")

    def test_custom_ffmpeg_wins(self):
        with patch.dict(os.environ, SHUTTLE_FFMPEG="bin/custom ffmpeg"):
            self.assertEqual(paths.find_ffmpeg(), str(paths.ROOT / "bin/custom ffmpeg"))

    def test_bundled_platform_name(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(paths, "WORK", Path(tmp)),
            patch.object(paths, "LOCAL", {}),
            patch.dict(os.environ, SHUTTLE_FFMPEG=""),
        ):
            directory = Path(tmp) / "encoder"
            directory.mkdir()
            for platform, exe in [
                ("win32", "ffmpeg.exe"),
                ("darwin", "ffmpeg"),
                ("linux", "ffmpeg"),
            ]:
                with self.subTest(platform=platform), patch.object(sys, "platform", platform):
                    path = directory / exe
                    path.touch()
                    path.chmod(0o755)
                    self.assertEqual(paths.find_ffmpeg(), str(path))

    def test_byte_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sha256"
            p.write_bytes(b"abc")
            self.assertEqual(
                paths.sha256_file(p),
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            )

    def test_writable_data_dir_is_used_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "data"
            self.assertEqual(paths.resolve_data_dir(target, fallback=lambda: Path(tmp) / "fallback"), target)

    def test_readonly_project_dir_falls_back_to_user_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "readonly"
            project.mkdir()
            fallback = Path(tmp) / "profile-data"
            with patch.object(Path, "mkdir", side_effect=PermissionError("denied")):
                self.assertEqual(paths.resolve_data_dir(project, fallback=lambda: fallback), fallback)

    def test_portable_runtime_detected_only_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(paths.bundled_runtime(root))
            exe = root / "runtime" / ("python.exe" if os.name == "nt" else "bin/python3")
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"")
            self.assertEqual(paths.bundled_runtime(root), exe)

    def test_model_download_creates_missing_parent_directories(self):
        from shuttle.setup import fetch_models

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "payload.bin"
            source.write_bytes(b"model-bytes")
            dest = root / "models" / "nested" / "dir" / "weight.onnx"
            url = source.as_uri()
            self.assertTrue(fetch_models._download(url, dest, sha=paths.sha256_file(source)))
            self.assertEqual(dest.read_bytes(), b"model-bytes")
            self.assertFalse(dest.with_suffix(".onnx.part").exists())


class Playback(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="Shuttle 测试 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.http.server_port
        for change in [
            patch.object(v, "DATA", self.root),
            patch.object(server, "HOST", f"127.0.0.1:{self.port}"),
            patch.object(server, "status", {}),
        ]:
            change.start()
            self.addCleanup(change.stop)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.http.shutdown)

    def request(self, url, method="GET", body=None, headers=None):
        c = HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            c.request(method, url, body=body, headers={"X-Shuttle": "1", **(headers or {})})
            result = c.getresponse()
            return result.status, result.headers, result.read()
        finally:
            c.close()

    def test_selection_edit_and_reopen(self):
        from shuttle.core import workflow
        d = self.root / "sample"
        d.mkdir()
        rows = [dict(start=t, end=t + n, winner="", land=None, verified=False)
                for t, n in [(1, 8), (12, 10), (25, 16)]]
        info = dict(name="match", duration=44, corners=None, initial=[0, 0], height=720,
                    rallies=rows, points=[], xyz=[], cuts=[], fps=30, doubles=False)
        v.save(d / "analysis.json", workflow.prepare(info, new=True))

        def post(operation, **body):
            status, _, response = self.request("/sample/" + operation, "POST", json.dumps(body))
            self.assertEqual(status, 200, response)
            return json.loads(response)

        rows[1].update(selected=False)
        rows[2].update(start=26, edited=True)
        result = post("selection", revision=0, rallies=rows)
        result = post("workflow", step=3, confirm=True, revision=result["workflow"]["revision"])
        self.assertFalse(result["workflow"]["scoring"])
        self.assertEqual(len(result["rallies"]), 3)
        rows[2].update(land=[900, 50, 20], verified=True)
        post("edit", initial=[0, 0], doubles=False, corners=None, rallies=rows)
        result = json.loads(self.request("/sample/analysis")[2])
        self.assertEqual(result["workflow"]["step"], 3)
        self.assertEqual(result["rallies"][2]["land"], [900, 50, 20])
        self.assertIsNone(result["rallies"][0]["land"])
        report = json.loads(self.request("/sample/insights")[2])
        self.assertEqual([r["duration"] for r in report["rallies"]], [15])
        post("workflow", step=5)
        result = json.loads(self.request("/api")[2])[0]
        self.assertIsNone(result["score"])
        self.assertEqual(result["step"], 5)

    def test_follow_preview_and_export_use_near_slot_after_swap(self):
        from shuttle.core import workflow

        d = self.root / 'sample'
        d.mkdir()
        rows = [dict(start=0, end=2), dict(start=3, end=4, identity=[1, 0])]
        info = workflow.prepare(dict(duration=4, height=720, fps=30, corners=[[1, 2]],
                                     doubles=False, rallies=rows), has_pose=True)
        rows[0]['selected'] = False
        tracks = [[[i, 0, -1, 0, [[x, 400, 1]] * 17] for i in range(90, 120)] for x in (300, 930)]
        v.save(d / 'players.json', dict(corners=info['corners'], tracks=tracks))
        with (patch.object(server, 'load', return_value=info),
              patch('shuttle.core.analysis.analyse', return_value={'players': 2, 'rallies': []}),
              patch('shuttle.engines.annotated.encode') as encode, patch.object(v, 'ff')):
            status, _, response = self.request('/sample/follow?view=portrait')
            self.assertEqual(status, 200, response)
            path, = json.loads(response)
            self.assertEqual(path['first'], 90)
            self.assertEqual(path['windows'][0], [97.5, 0, 405, 720])
            options = json.dumps(dict(follow='portrait', layers=['bones']))
            status, _, response = self.request('/sample/render', 'POST', options, {'X-Selected': '1'})
            self.assertEqual(status, 200, response)
            encode.assert_called_once()
            self.assertEqual(encode.call_args.kwargs['windows'], path['windows'])
            self.assertEqual(encode.call_args.kwargs['view'], 'portrait')
            self.assertEqual(encode.call_args.args[4][1][90][0][0], 300)

    def test_review_export_respects_player_and_visible_layers(self):
        from shuttle.core import workflow
        d = self.root / "sample"
        d.mkdir()
        rows = [dict(start=0, end=15, winner="A", land=None, verified=False)]
        info = dict(name="match", duration=15, corners=None, initial=[0, 0], height=720,
                    rallies=rows, points=[], xyz=[], cuts=[], fps=30, doubles=False)
        v.save(d / "analysis.json", workflow.prepare(info, has_pose=True))
        v.save(d / "players.json", dict(tracks=[[[1, 0, -1, 0, []]], [[1, 0, 1, 0, []]]]))
        options = {"layers": ["bones", "retain"], "player": "1"}
        with (patch("shuttle.core.analysis.analyse", return_value={"players": 2, "rallies": []}),
              patch("shuttle.engines.annotated.encode") as encode, patch.object(v, "ff")):
            status, _, _ = self.request("/sample/render", "POST", json.dumps(options), {"X-Selected": "1"})
        self.assertEqual(status, 200)
        rendered, _, tracks, floors = encode.call_args.args[2:6]
        self.assertEqual(rendered["layers"], options["layers"])
        self.assertEqual(tracks, [{}, {1: []}])
        self.assertEqual(floors, [{}, {1: [0, 1]}])
        self.assertEqual(server.load(d)["rallies"][0]["winner"], "A")

        # The export dialog can omit the skeleton while keeping other overlays.
        options = {"layers": ["ball", "cards"], "player": "all", "denoise": False}
        with (patch("shuttle.core.analysis.analyse", return_value={"players": 2, "rallies": []}),
              patch("shuttle.engines.annotated.encode") as encode, patch.object(v, "ff")):
            status, _, _ = self.request("/sample/render", "POST", json.dumps(options), {"X-Selected": "1"})
        self.assertEqual(status, 200)
        rendered = encode.call_args.args[2]
        self.assertEqual(rendered["layers"], options["layers"])
        self.assertNotIn("bones", rendered["layers"])


    def test_collection_manifest_resolution_and_edit_tolerance(self):
        from shuttle.core import collection, workflow
        d = self.root / "sample"
        d.mkdir()
        rows = [dict(start=1, end=6, winner="", land=None, verified=False),
                dict(start=10, end=18, winner="", land=None, verified=False)]
        info = dict(name="source-a.mp4", duration=20, corners=None, initial=[0, 0], height=720,
                    rallies=rows, points=[], xyz=[], cuts=[], fps=30, doubles=False)
        v.save(d / "analysis.json", workflow.prepare(info, new=True))
        project = v.DATA / "sample"
        data = collection.save_collection(
            d,
            dict(name="  周末   合集  ", items=[
                dict(project="sample", rally="r2", aliases=[]),
                dict(project="sample", rally="r1", aliases=[]),
            ]),
        )
        self.assertEqual(data["name"], "周末 合集")
        self.assertEqual(len(data["items"]), 2)
        summary = collection.summary(data, {"sample": v.review(info)})
        self.assertEqual([(i["rally"], i["exists"], i["duration"]) for i in summary["items"]],
                         [("r2", True, 8.0), ("r1", True, 5.0)])
        # A split can replace the original uid; aliases still resolve its old reference.
        info["rallies"][0]["uid"] = "r100"
        data["items"][1]["aliases"] = ["r100"]
        summary = collection.summary(data, {"sample": v.review(info)})
        self.assertTrue(summary["items"][1]["exists"])
        data["items"].append(dict(uid="missing", project="missingproject", rally="r9"))
        data["items"].append(dict(uid="gone", project="sample", rally="deleted"))
        summary = collection.summary(data, {"sample": v.review(info)})
        self.assertFalse(summary["items"][2]["exists"])
        self.assertFalse(summary["items"][3]["exists"])
        self.assertIn("源项目", summary["items"][2]["reason"])
        self.assertIn("回合", summary["items"][3]["reason"])

    def test_collection_api_create_update_and_reject_unknown(self):
        from shuttle.core import workflow
        d = self.root / "sample"
        d.mkdir()
        info = dict(name="source.mp4", duration=20, corners=None, initial=[0, 0], height=720,
                    rallies=[dict(start=1, end=6, winner="", land=None, verified=False)],
                    points=[], xyz=[], cuts=[], fps=30, doubles=False)
        v.save(d / "analysis.json", workflow.prepare(info, new=True))
        status, _, body = self.request(
            "/api/collections", "POST",
            json.dumps({"name": "跨源合集", "items": [{"project": "sample", "rally": "r1"}]}),
        )
        self.assertEqual(status, 200, body)
        created = json.loads(body)
        cid = created["id"]
        self.assertEqual(created["duration"], 5.0)
        status, _, body = self.request(
            f"/api/collections/{cid}", "POST",
            json.dumps({"name": "改名合集", "items": []}),
        )
        self.assertEqual(status, 200, body)
        changed = json.loads(body)
        self.assertEqual(changed["name"], "改名合集")
        self.assertEqual(changed["items"], [])
        status, _, body = self.request("/api/collections")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)[0]["id"], cid)
        status, _, body = self.request("/api/collections/" + "f" * 32, "GET")
        self.assertEqual(status, 400, body)
        status, _, body = self.request(
            "/api/collections", "POST", json.dumps({"name": "bad", "items": [{"project": "../x", "rally": "r1"}]}),
        )
        self.assertEqual(status, 400, body)

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_collection_export_orders_cross_project_rallies(self):
        import subprocess
        from shuttle.core import workflow
        projects = []
        for key, color in [("proja", "red"), ("projb", "blue")]:
            d = self.root / key
            d.mkdir()
            v.ff(["-f", "lavfi", "-i", f"color=size=160x90:rate=30:duration=1:color={color}",
                  "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                  "-c:v", "libx264", "-c:a", "aac", d / "video.mp4"])
            info = dict(name=f"{key}.mp4", duration=1, size=[160, 90], sourceSize=[160, 90],
                        quality="compact", corners=None, initial=[0, 0], height=720,
                        rallies=[dict(start=0, end=1, winner="", land=None, verified=False)],
                        points=[], xyz=[], cuts=[], fps=30, doubles=False)
            v.save(d / "analysis.json", workflow.prepare(info, new=True))
            projects.append((key, d))
        # Wrong dimensions must be rejected before any output is written.
        first = projects[0][1]
        info = server.load(first)
        info["size"] = [320, 180]
        v.save(first / "analysis.json", info)
        status, _, body = self.request("/api/collections", "POST",
                                       json.dumps({"name": "合集", "items": [
                                           {"project": "proja", "rally": "r1"},
                                           {"project": "projb", "rally": "r1"}]}))
        self.assertEqual(status, 200, body)
        cid = json.loads(body)["id"]
        status, _, body = self.request(f"/api/collections/{cid}/export", "POST", json.dumps({"overlay": False}))
        self.assertEqual(status, 400, body)
        self.assertIn("分辨率", json.loads(body)["error"])
        # Restore equal specs and verify export contains both clips in requested order.
        info = server.load(first)
        info["size"] = [160, 90]
        info["sourceSize"] = [160, 90]
        info["quality"] = "compact"
        v.save(first / "analysis.json", info)
        restored = server.load(first)
        self.assertEqual((media.size(restored), restored["fps"]), ([160, 90], 30))
        status, _, body = self.request(f"/api/collections/{cid}/export", "POST", json.dumps({"overlay": False}))
        self.assertEqual(status, 200, body)
        out = self.root / cid / "rallies.mp4"
        self.assertTrue(out.is_file())
        cap = v.capture(out)
        try:
            self.assertAlmostEqual(cap.get(v.cv.CAP_PROP_FRAME_COUNT), 60, delta=2)
        finally:
            cap.release()
        raw = subprocess.check_output([v.FF, "-v", "error", "-i", str(out), "-vf",
                                       r"select=eq(n\,5)+eq(n\,55),scale=1:1", "-f", "rawvideo",
                                       "-pix_fmt", "rgb24", "-"])
        self.assertGreater(raw[0], raw[1] + 30)

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_collection_export_tolerates_missing_size_metadata(self):
        from shuttle.core import workflow
        projects = []
        for key, color in [("missinga", "green"), ("missingb", "yellow")]:
            d = self.root / key
            d.mkdir()
            v.ff(["-f", "lavfi", "-i", f"color=size=160x90:rate=30:duration=1:color={color}",
                  "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
                  "-c:v", "libx264", "-c:a", "aac", d / "video.mp4"])
            info = dict(name=f"{key}.mp4", duration=1, corners=None, initial=[0, 0], height=720,
                        rallies=[dict(start=0, end=1, winner="", land=None, verified=False)],
                        points=[], xyz=[], cuts=[], fps=30, doubles=False)
            v.save(d / "analysis.json", workflow.prepare(info, new=True))
            projects.append(d)
        status, _, body = self.request("/api/collections", "POST",
                                       json.dumps({"name": "旧记录合集", "items": [
                                           {"project": "missinga", "rally": "r1"},
                                           {"project": "missingb", "rally": "r1"}]}))
        self.assertEqual(status, 200, body)
        cid = json.loads(body)["id"]
        status, _, body = self.request(f"/api/collections/{cid}/export", "POST", json.dumps({"overlay": False}))
        self.assertEqual(status, 200, body)
        out = self.root / cid / "rallies.mp4"
        self.assertTrue(out.is_file())
        cap = v.capture(out)
        try:
            self.assertAlmostEqual(cap.get(v.cv.CAP_PROP_FRAME_COUNT), 60, delta=2)
        finally:
            cap.release()

    def test_audio_filter_applies_only_when_requested(self):
        from shuttle.core import workflow
        info = dict(quality="proxy", size=[640, 360], sourceSize=[1280, 720])
        self.assertEqual(
            media.audio_filters(info, 1.0, 2.0, denoise=True),
            v.audio_filter(True) + ",atrim=start=1.0:end=2.0,asetpts=PTS-STARTPTS",
        )
        self.assertEqual(
            media.audio_filters(info, 1.0, 2.0, denoise=False),
            "atrim=start=1.0:end=2.0,asetpts=PTS-STARTPTS",
        )
        self.assertEqual(media.audio_filters(info), "")
        self.assertEqual(media.audio_filters(info, denoise=True), v.audio_filter(True))
        # Old records without the option remain unchanged and are not filtered by default.
        self.assertEqual(media.audio_filters({"quality": "proxy"}), "")
        self.assertEqual(media.audio_filters({"quality": "proxy"}, denoise=False), "")
        # The playback/export switch owns denoise; workflow does not bake a default into the record.
        prepared = workflow.prepare({**info, "name": "match", "duration": 5, "fps": 30,
                                     "rallies": [], "points": [], "cuts": []}, new=True)
        self.assertNotIn("audio_denoise", prepared)

    def test_browser_ranges(self):
        d = self.root / "sample"
        d.mkdir()
        (d / "video.mp4").write_bytes(b"0123456789")
        url = "/sample/video.mp4"
        status, headers, body = self.request(url, "HEAD")
        self.assertEqual((status, headers["Content-Length"], body), (200, "10", b""))
        for bounds, data in [("0-1", b"01"), ("8-", b"89"), ("-3", b"789"), ("6-100", b"6789")]:
            status, headers, body = self.request(url, headers={"Range": "bytes=" + bounds})
            self.assertEqual((status, body), (206, data))
        status, headers, _ = self.request(url, headers={"Range": "bytes=10-"})
        self.assertEqual((status, headers["Content-Range"]), (416, "bytes */10"))

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_path_import_references_original_without_copying(self):
        decoy = self.root / "not-video.avi"
        decoy.write_bytes(b"x" * 64)
        missing = self.root / "missing.mp4"
        for body, expected in [
            (json.dumps({"path": "relative.mp4"}), "绝对路径"),
            (json.dumps({"path": str(missing)}), "找不到"),
            (json.dumps({"path": str(decoy)}), "仅支持 MP4 / MOV / M4V"),
            (b"{", "导入参数"),
        ]:
            status, _, response = self.request("/import-path", "POST", body)
            self.assertEqual(status, 400, response)
            self.assertIn(expected, json.loads(response)["error"])

        with tempfile.TemporaryDirectory(prefix="外部原片 ") as folder:
            origin = Path(folder)
            src = origin / "原片 路径.mp4"
            v.ff(
                [
                    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=2",
                    "-f", "lavfi", "-i", "sine=frequency=1000:duration=2",
                    "-c:v", "libx264", "-c:a", "aac", src,
                ]
            )
            before = src.read_bytes(), src.stat().st_mtime_ns
            before_files = sorted(origin.iterdir())
            status, _, response = self.request(
                "/import-path", "POST", json.dumps({"path": str(src)})
            )
            self.assertEqual(status, 200, response)
            key = json.loads(response)
            base = f"/{key}/"
            for _ in range(400):
                state = json.loads(self.request(base + "status")[2])
                if state["percent"] in (-1, 100):
                    break
                time.sleep(0.1)
            self.assertEqual(state["percent"], 100, state)
            info = json.loads(self.request(base + "analysis")[2])
            d = self.root / key
            self.assertEqual(info["name"], src.name)
            self.assertEqual(info["quality"], "proxy")
            self.assertEqual(info["sourcePath"], str(src.resolve()))
            self.assertEqual((info["sourceSize"], info["size"]), ([1280, 720], [1280, 720]))
            self.assertFalse((d / "source.mp4").exists())
            self.assertFalse((d / "input.mp4").exists())
            self.assertTrue((d / "video.mp4").is_file())
            self.assertEqual(media.master(d, info), src.resolve())
            video = media.inference_video(d, info)
            self.assertEqual(video.path, src.resolve())
            self.assertEqual(video.proxy, d / "video.mp4")
            with media.frames(video, 3, 5) as stream:
                self.assertEqual([im.shape[:2] for im in stream], [(720, 1280)] * 2)

            # Relative HTTP range requests read the referenced original byte-for-byte.
            self.assertEqual(self.request(base + "source.mp4", "HEAD")[0], 200)
            status, _, block = self.request(
                base + "source.mp4", headers={"Range": "bytes=7-38"}
            )
            self.assertEqual((status, block), (206, before[0][7:39]))

            # Original-audio denoise reads the external file, caching only in the project.
            status, _, body = self.request(base + "audio-denoise?original=1")
            self.assertEqual(status, 200, body)
            self.assertTrue((d / "source-denoised.mp4").is_file())
            self.assertEqual(self.request(base + "source-denoised.mp4", "HEAD")[0], 200)

            info["workflow"].update(confirmed=True, step=5)
            for index, row in enumerate(info["rallies"]):
                row["selected"] = index == 0
            v.save(d / "analysis.json", info)
            status, _, body = self.request(
                base + "export", "POST", json.dumps({"denoise": True}), {"X-Selected": "1"}
            )
            self.assertEqual(status, 200, body)
            out = d / "rallies.mp4"
            v.ff(["-xerror", "-i", str(out), "-map", "0:v", "-map", "0:a", "-f", "null", "-"])
            cap = v.capture(out)
            try:
                self.assertEqual(cap.get(v.cv.CAP_PROP_FRAME_WIDTH), 1280)
                self.assertEqual(cap.get(v.cv.CAP_PROP_FRAME_HEIGHT), 720)
            finally:
                cap.release()
            self.assertEqual(src.read_bytes(), before[0])
            self.assertEqual(src.stat().st_mtime_ns, before[1])
            self.assertEqual(sorted(origin.iterdir()), before_files)

            # Moving the original makes reference-only operations fail clearly.
            moved = origin / "已移动.mp4"
            src.rename(moved)
            with self.assertRaisesRegex(ValueError, "引用的原片"):
                media.master(d, info)
            with self.assertRaisesRegex(ValueError, "引用的原片"):
                server.export(d)
            self.assertEqual(self.request(base + "source.mp4", "HEAD")[0], 404)
            self.assertEqual(self.request(base + "audio-denoise?original=1")[0], 400)

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_first_run_and_exports(self):
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(json.loads(self.request("/api")[2]), [])
        src = self.root / "原片 sample.mp4"
        # A missing quality header selects proxy. Old original-mode clients remain compatible.
        cases = [
            (30, "compact", "320x180", (1280, 720)),
            (60, "compact", "320x180", (1280, 720)),
            (30, "original", "1920x1080", (1920, 1080)),
            (60, "proxy", "1600x900", (1280, 720)),
            (60, "direct", "320x180", (320, 180)),
        ]
        for rate, quality, source_size, size in cases:
            with self.subTest(rate=rate, quality=quality):
                v.ff(
                    [
                        "-f",
                        "lavfi",
                        "-i",
                        f"color=size={source_size}:duration=1:rate={rate}",
                        "-f",
                        "lavfi",
                        "-i",
                        "sine=frequency=1000:duration=1",
                        "-c:v",
                        "libx264",
                        "-c:a",
                        "aac",
                        src,
                    ]
                )
                headers = {"X-Name": "%E6%AF%94%E8%B5%9B.mp4"}
                if quality != "proxy":
                    headers["X-Quality"] = quality
                status, _, body = self.request("/upload", "POST", src.read_bytes(), headers)
                self.assertEqual(status, 200)
                key = json.loads(body)
                base = "/" + key + "/"
                for _ in range(300):
                    state = json.loads(self.request(base + "status")[2])
                    if state["percent"] in (-1, 100):
                        break
                    time.sleep(0.1)
                self.assertEqual(state["percent"], 100, state)
                info = json.loads(self.request(base + "analysis")[2])
                self.assertEqual(info["name"], "比赛.mp4")
                self.assertEqual(info["duration"], 1)
                d = self.root / key
                source_dims = list(map(int, source_size.split("x")))
                self.assertEqual(info["sourceSize"], source_dims)
                self.assertFalse((d / "input.mp4").exists())
                self.assertEqual((d / "source.mp4").exists(), quality == "proxy")
                if quality in ("direct", "proxy"):
                    self.assertEqual(media.master(d, info).read_bytes(), src.read_bytes())
                if quality == "proxy":
                    self.assertEqual(self.request(base + "source.mp4", "HEAD")[0], 200)
                    status, _, block = self.request(base + "source.mp4", headers={"Range": "bytes=5-63"})
                    self.assertEqual((status, block), (206, src.read_bytes()[5:64]))
                    with media.frames(media.inference_video(d, info), 6, 8) as stream:
                        self.assertEqual([im.shape[:2] for im in stream], [(900, 1600)] * 2)
                export_size = tuple(source_dims) if quality == "proxy" else size
                self.assertEqual(info["fps"], rate)
                self.assertEqual(info["quality"], quality)
                self.assertEqual(info["size"], list(size))
                for action, filename in [("export", "rallies.mp4"), ("render", "highlight.mp4")]:
                    with self.subTest(export=action):
                        self.assertEqual(self.request(base + action, "POST", b"")[0], 200)
                        self.assertEqual(
                            self.request(base + filename, headers={"Range": "bytes=0-1"})[0], 206
                        )
                        path = self.root / key / filename
                        v.ff(
                            ["-xerror", "-i", path, "-map", "0:v", "-map", "0:a", "-f", "null", "-"]
                        )
                        cap = v.capture(path)
                        try:
                            self.assertEqual(cap.get(v.cv.CAP_PROP_FPS), rate)
                            width = cap.get(v.cv.CAP_PROP_FRAME_WIDTH)
                            height = cap.get(v.cv.CAP_PROP_FRAME_HEIGHT)
                            self.assertEqual((width, height), export_size)
                            self.assertEqual(round(cap.get(v.cv.CAP_PROP_FRAME_COUNT)), rate)
                        finally:
                            cap.release()
                if quality == "proxy":
                    (d / "source.mp4").unlink()
                    with self.assertRaisesRegex(ValueError, "原片"):
                        server.export(d)
                    with self.assertRaisesRegex(ValueError, "原片"):
                        media.inference_video(d, info)

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_audio_denoise_preview_endpoint_and_export_option(self):
        import subprocess

        src = self.root / "noisy.mp4"
        v.ff(
            [
                "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30:duration=2",
                "-f", "lavfi", "-i", "anoisesrc=color=pink:amplitude=0.1:duration=2",
                "-c:v", "libx264", "-c:a", "aac", src,
            ]
        )

        def rms(path):
            out = subprocess.check_output(
                [
                    v.FF, "-nostdin", "-v", "error", "-i", str(path),
                    "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-",
                ]
            )
            samples = v.np.frombuffer(out, dtype="<i2").astype(v.np.float32) / 32768
            return float(v.np.sqrt(v.np.mean(samples * samples) + 1e-12))

        headers = {"X-Name": "%E5%99%AA%E5%A3%B0.mp4", "X-Quality": "proxy"}
        status, _, body = self.request("/upload", "POST", src.read_bytes(), headers)
        self.assertEqual(status, 200, body)
        key = json.loads(body)
        base = f"/{key}/"
        for _ in range(400):
            state = json.loads(self.request(base + "status")[2])
            if state["percent"] in (-1, 100):
                break
            time.sleep(0.1)
        self.assertEqual(state["percent"], 100, state)
        info = json.loads(self.request(base + "analysis")[2])
        self.assertFalse(info.get("audio_denoise", False))
        d = self.root / key
        # Import keeps original audio; only the source copy is kept for export/preview.
        self.assertEqual((d / "source.mp4").read_bytes(), src.read_bytes())
        self.assertFalse(media.audio_filters(info, denoise=True) == "")
        # Select a rally before export/render operations.
        info["workflow"].update(confirmed=True, step=5)
        for index, row in enumerate(info["rallies"]):
            row["selected"] = index == 0
        v.save(d / "analysis.json", info)

        status, _, body = self.request(base + "audio-denoise?original=0")
        self.assertEqual(status, 200, body)
        denoised = d / "video-denoised.mp4"
        self.assertTrue(denoised.is_file())
        self.assertLess(rms(denoised), rms(d / "video.mp4") * 0.55)
        self.assertLess(rms(denoised), rms(d / "source.mp4") * 0.55)
        cap = v.capture(d / "video.mp4")
        original_frames = int(cap.get(v.cv.CAP_PROP_FRAME_COUNT))
        cap.release()
        cap = v.capture(denoised)
        self.assertEqual(int(cap.get(v.cv.CAP_PROP_FRAME_COUNT)), original_frames)
        cap.release()
        status, _, block = self.request(base + "video-denoised.mp4", headers={"Range": "bytes=0-31"})
        self.assertEqual((status, len(block)), (206, 32))
        # HEAD also serves the cached denoised file.
        self.assertEqual(self.request(base + "video-denoised.mp4", "HEAD")[0], 200)

        # Export options are independent of the analysis record: explicit on/off both work.
        for flag, filename in ((True, "with-denoise.mp4"), (False, "raw-audio.mp4")):
            action = "render" if flag else "export"
            status, _, body = self.request(
                base + action, "POST", json.dumps({"denoise": flag}), {"X-Selected": "1"}
            )
            self.assertEqual(status, 200, body)
            out = d / ("highlight.mp4" if flag else "rallies.mp4")
            v.ff(["-xerror", "-i", str(out), "-map", "0:v", "-map", "0:a", "-f", "null", "-"])
            if flag:
                self.assertLess(rms(out), rms(src) * 0.55)
            else:
                self.assertGreater(rms(out), rms(src) * 0.9)
        # Direct imports have no retained original, so original-denoise is unavailable.
        status, _, body = self.request("/upload", "POST", src.read_bytes(), {"X-Name": "d.mp4", "X-Quality": "direct"})
        self.assertEqual(status, 200, body)
        direct = json.loads(body)
        dbase = f"/{direct}/"
        for _ in range(400):
            state = json.loads(self.request(dbase + "status")[2])
            if state["percent"] in (-1, 100):
                break
            time.sleep(0.1)
        self.assertEqual(state["percent"], 100, state)
        self.assertEqual(self.request(dbase + "audio-denoise?original=1")[0], 400)
        self.assertEqual(self.request(dbase + "source-denoised.mp4", "HEAD")[0], 404)
        # The preview denoise copy still works for direct imports (proxy video exists).
        self.assertEqual(self.request(dbase + "audio-denoise?original=0")[0], 200)
        self.assertTrue((self.root / direct / "video-denoised.mp4").is_file())

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_variable_rate_seeks_and_selected_silent_exports(self):
        d = self.root / "sample"
        d.mkdir()
        v.ff([
            "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=60:duration=4",
            "-vf", "select='if(lt(t,2),not(mod(n,2)),1)'", "-fps_mode", "vfr",
            "-c:v", "libx264", "-g", 30, d / "input.mp4",
        ])
        server.analyse(d, "variable.mp4")
        info = server.load(d)
        fps = info["fps"]
        original = media.inference_video(d, info)
        with media.frames(original, 0, 135) as stream:
            reference = [im for i, im in enumerate(stream) if i >= 128]
        with media.frames(original, 128, 135) as stream:
            actual = list(stream)
        self.assertTrue(v.np.array_equal(reference, actual))
        self.assertEqual(info["size"], [320, 180])  # no upscaling a small source
        info["workflow"]["padding"] = 0
        info["rallies"] = [
            dict(uid=str(i), start=start / fps, end=(start + 15) / fps, selected=i != 1,
                 land=None, verified=False, winner="")
            for i, start in enumerate((15, 65, 120))
        ]
        v.save(d / "analysis.json", info)
        for overlay, file in [(False, "rallies.mp4"), (True, "highlight.mp4")]:
            server.export(d, overlay=overlay, selected_only=True)
            cap = v.capture(d / file)
            try:
                self.assertEqual(cap.get(v.cv.CAP_PROP_FRAME_COUNT), 30)
                self.assertAlmostEqual(cap.get(v.cv.CAP_PROP_FPS), fps, delta=0.1)
            finally:
                cap.release()
            self.assertFalse((d / "overlay-temp.mp4").exists())


if __name__ == "__main__":
    unittest.main()
