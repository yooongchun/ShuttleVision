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
import runtime_paths as paths
import server
import vision as v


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
        import workflow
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
    def test_first_run_and_exports(self):
        self.assertEqual(self.request("/")[0], 200)
        self.assertEqual(json.loads(self.request("/api")[2]), [])
        src = self.root / "原片 sample.mp4"
        # Import quality: compact fits the replay into 1280x720, original keeps the
        # source resolution. Both keep the source frame rate.
        cases = [
            (30, "compact", "320x180", (1280, 720)),
            (60, "compact", "320x180", (1280, 720)),
            (30, "original", "1920x1080", (1920, 1080)),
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
                status, _, body = self.request(
                    "/upload",
                    "POST",
                    src.read_bytes(),
                    {"X-Name": "%E6%AF%94%E8%B5%9B.mp4", "X-Quality": quality},
                )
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
                # The replay and every export keep the frame rate and size chosen at import.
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
                            self.assertEqual((width, height), size)
                            self.assertEqual(round(cap.get(v.cv.CAP_PROP_FRAME_COUNT)), rate)
                        finally:
                            cap.release()


if __name__ == "__main__":
    unittest.main()
