"""Portable, recording-free tests for the video gallery scanner and API."""

import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle import server
from shuttle.core import gallery, vision as v


def write(path, data=b"x" * 100):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class Dates(unittest.TestCase):
    def test_infer_from_folder_names_and_mtime(self):
        cases = [
            (["2026-12-13", "a.mp4"], "2026-12-13"),
            (["训练", "2026.01.05", "sub", "b.mp4"], "2026-01-05"),
            (["2026_2_3"], "2026-02-03"),
            (["20261231"], "2026-12-31"),
            (["2026年7月4日"], "2026-07-04"),
            (["2025", "11", "9"], "2025-11-09"),
            (["2026-12-13", "2026-11-01"], "2026-11-01"),
            (["v2-2025-99-40"], None),
        ]
        mtime = dt.datetime(2024, 5, 6, 12).timestamp()
        for parts, expected in cases:
            with self.subTest(parts=parts):
                got = gallery.infer_date(parts, mtime)
                self.assertEqual(got, expected or "2024-05-06")


class ScanAndApi(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="Shuttle 画廊 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.http.server_port
        for change in [
            patch.object(v, "DATA", self.data),
            patch.object(server, "HOST", f"127.0.0.1:{self.port}"),
            patch.object(server, "status", {}),
            patch.object(gallery, "probe", lambda path: dict(width=1280, height=720, fps=30.0, duration=10.0)),
            patch.object(gallery, "make_thumb", lambda src, dest, duration=0.0: (
                dest.parent.mkdir(parents=True, exist_ok=True), dest.write_bytes(b"\xff\xd8" + b"0" * 300), dest
            )[-1]),
        ]:
            change.start()
            self.addCleanup(change.stop)
        gallery.reset_memory()
        self.addCleanup(gallery.reset_memory)
        self.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.shutdown)

    def request(self, url, method="GET", body=None, headers=None):
        c = HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            c.request(method, url, body=body, headers={"X-Shuttle": "1", **(headers or {})})
            result = c.getresponse()
            return result.status, result.headers, result.read()
        finally:
            c.close()

    def post(self, url, payload):
        status, _, body = self.request(url, "POST", json.dumps(payload))
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def wait_active(self):
        for _ in range(200):
            state = json.loads(self.request("/api/gallery")[2])
            if not state["stats"]["pending"] and not state["stats"]["analyzing"]:
                return state
            time.sleep(0.05)
        self.fail("gallery background work did not finish")

    def test_folder_management_scan_and_grouping(self):
        media = self.root / "media"
        write(media / "2026-12-13" / "single_a.mp4")
        write(media / "2026-12-13" / "sub" / "DOUBLE_B.MOV")
        write(media / "2026-12-12" / "clip.m4v")
        write(media / "2026-12-12" / "notes.txt")
        write(media / ".hidden" / "secret.mp4")
        write(media / "._clip.m4v")
        write(media / ".draft.mp4")
        write(media / "empty.mp4", b"")
        write(media / "sample.mkv")

        state = self.post("/api/gallery/folders", {"path": str(media)})
        self.assertEqual(state["stats"]["total"], 3)
        names = sorted(item["name"] for item in state["items"])
        self.assertEqual(names, ["DOUBLE_B.MOV", "clip.m4v", "single_a.mp4"])
        by_name = {item["name"]: item for item in state["items"]}
        self.assertEqual(by_name["single_a.mp4"]["date"], "2026-12-13")
        self.assertEqual(by_name["DOUBLE_B.MOV"]["date"], "2026-12-13")
        self.assertEqual(by_name["DOUBLE_B.MOV"]["rel"], "2026-12-13/sub/DOUBLE_B.MOV")
        self.assertEqual(by_name["clip.m4v"]["date"], "2026-12-12")
        self.assertFalse(by_name["single_a.mp4"]["tooLarge"])

        state = self.wait_active()
        item = next(i for i in state["items"] if i["name"] == "single_a.mp4")
        self.assertEqual((item["duration"], item["width"], item["height"], item["fps"]), (10.0, 1280, 720, 30.0))
        self.assertTrue(item["thumb"])

        for payload, message in [
            ({"path": str(media)}, "已在列表"),
            ({"path": str(media / "2026-12-13")}, "已包含"),
            ({"path": "relative"}, "绝对路径"),
            ({"path": str(media / "missing")}, "找不到"),
            ({"path": str(media / "2026-12-12" / "notes.txt")}, "不是文件夹"),
            ({"path": ""}, "完整路径"),
        ]:
            status, _, body = self.request("/api/gallery/folders", "POST", json.dumps(payload))
            self.assertEqual(status, 400, body)
            self.assertIn(message, json.loads(body)["error"])

        # Loopback checks still apply to the new endpoints.
        status, _, _ = self.request("/api/gallery/folders", "POST", json.dumps({"path": str(media)}),
                                    {"X-Shuttle": "0"})
        self.assertEqual(status, 403)

        # Thumbnails and media are served only for indexed videos inside a registered root.
        sid = by_name["single_a.mp4"]["id"]
        status, headers, body = self.request(f"/gallery/thumb/{sid}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        status, headers, body = self.request(f"/gallery/media/{sid}", headers={"Range": "bytes=0-9"})
        self.assertEqual((status, headers["Content-Type"], len(body)), (206, "video/mp4", 10))
        self.assertEqual(self.request(f"/gallery/media/{sid}", "HEAD")[0], 200)
        self.assertEqual(self.request("/gallery/media/" + "0" * 20)[0], 404)
        self.assertEqual(self.request("/gallery/thumb/not-an-id")[0], 404)

        # A parent folder replaces registered descendants.
        parent = self.root
        state = self.post("/api/gallery/folders", {"path": str(parent)})
        self.assertEqual([f["path"] for f in state["folders"]], [str(parent.resolve())])
        self.assertEqual(state["stats"]["total"], 3)

        # Removing the folder drops its items and index entries, never the files.
        state = self.post("/api/gallery/folders/remove", {"path": str(parent.resolve())})
        self.assertEqual((state["folders"], state["items"]), ([], []))
        self.assertTrue((media / "2026-12-13" / "single_a.mp4").is_file())
        self.assertTrue((self.data / "gallery.json").is_file())

    def test_rescan_detects_changes_and_deletions(self):
        media = self.root / "media"
        first = write(media / "2026-12-13" / "a.mp4", b"a" * 100)
        self.post("/api/gallery/folders", {"path": str(media)})
        state = self.wait_active()
        old = state["items"][0]
        self.assertTrue(old["thumb"])

        # Unchanged rescan keeps the cached metadata (probe is not called again).
        with patch.object(gallery, "probe", side_effect=AssertionError("should not re-probe")):
            state = self.post("/api/gallery/scan", {})
        self.assertEqual(state["items"][0]["id"], old["id"])
        self.assertTrue(state["items"][0]["thumb"])

        # Modified file invalidates the cache and thumbnail.
        first.write_bytes(b"a" * 200)
        state = self.post("/api/gallery/scan", {"path": str(media)})
        state = self.wait_active()
        changed = state["items"][0]
        self.assertEqual(changed["size"], 200)
        self.assertNotEqual(changed["stamp"], old["stamp"])
        self.assertTrue(changed["thumb"])

        # Deleted file disappears from the index and its thumbnail cache is cleaned.
        first.unlink()
        state = self.post("/api/gallery/scan", {})
        self.assertEqual(state["items"], [])
        self.assertFalse((self.data / "gallery" / "thumbs" / (old["id"] + ".jpg")).exists())

        # Removing an unknown folder is rejected.
        status, _, body = self.request("/api/gallery/folders/remove", "POST",
                                       json.dumps({"path": str(self.root / "not-registered")}))
        self.assertEqual(status, 400)
        self.assertIn("不在列表", json.loads(body)["error"])

        # Removing the registered folder succeeds even when given an equivalent path form.
        status, _, body = self.request("/api/gallery/folders/remove", "POST",
                                       json.dumps({"path": str(media)}))
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["folders"], [])

    def test_projects_are_matched_and_unlinked_listed(self):
        media = self.root / "media"
        src = write(media / "2026-12-13" / "match.mp4", b"m" * 100)
        self.post("/api/gallery/folders", {"path": str(media)})
        state = self.wait_active()
        self.assertEqual(state["items"][0]["status"], "unanalyzed")
        self.assertEqual(state["unlinked"], [])

        def project(pid, name, source_path=None, quality="proxy"):
            d = self.data / pid
            d.mkdir()
            info = dict(name=name, duration=60, fps=30, size=[1280, 720], rallies=[
                dict(start=0, end=20, selected=True), dict(start=30, end=40, selected=False)], quality=quality)
            if source_path:
                info["sourcePath"] = source_path
            v.save(d / "analysis.json", info)
            return d

        project("a" * 32, "match.mp4", str(src.resolve()))
        project("b" * 32, "uploaded.mp4", quality="proxy")
        project("c" * 32, "other.mp4", str((media / "gone.mp4").resolve()))

        state = json.loads(self.request("/api/gallery")[2])
        item = state["items"][0]
        self.assertEqual(item["status"], "analyzed")
        self.assertEqual(item["project"]["id"], "a" * 32)
        self.assertEqual((item["project"]["rallies"], item["project"]["selected"], item["project"]["step"]), (2, 1, 5))
        unlinked = sorted(p["name"] for p in state["unlinked"])
        self.assertEqual(unlinked, ["other.mp4", "uploaded.mp4"])
        self.assertEqual((state["stats"]["analyzed"], state["stats"]["unlinked"]), (1, 2))

    def test_import_from_gallery_validates_and_deduplicates(self):
        media = self.root / "media"
        video = write(media / "2026-12-13" / "new.mp4", b"v" * 100)
        self.post("/api/gallery/folders", {"path": str(media)})
        self.wait_active()

        started = []
        def fake_start(project_id, src):
            started.append((project_id, src))
            server.status[project_id] = dict(percent=1, text="等待分析")
            def finish():
                time.sleep(0.15)
                d = v.DATA / project_id
                d.mkdir(exist_ok=True)
                v.save(d / "analysis.json", dict(name=src.name, duration=10, fps=30, size=[1280, 720],
                                                 quality="proxy", sourcePath=str(src), rallies=[]))
                server.status[project_id] = dict(percent=100, text="完成")
            threading.Thread(target=finish, daemon=True).start()
            return project_id

        from shuttle.core import gallery as g
        with patch.object(server, "start_gallery_import", side_effect=fake_start):
            # Not under a registered folder / wrong extension / missing.
            status, _, body = self.request("/api/gallery/import", "POST",
                                           json.dumps({"path": str(self.root / "outside.mp4")}))
            self.assertEqual(status, 400, body)
            write(self.root / "outside.mp4")
            status, _, body = self.request("/api/gallery/import", "POST",
                                           json.dumps({"path": str(self.root / "outside.mp4")}))
            self.assertEqual(status, 400, body)
            self.assertIn("添加到画廊", json.loads(body)["error"])

            result = self.post("/api/gallery/import", {"path": str(video)})
            self.assertEqual((result["existing"], result["analyzing"]), (False, True))
            pid = result["id"]
            self.assertEqual(started, [(pid, video.resolve())])
            # A second request while analysing reuses the same job.
            again = self.post("/api/gallery/import", {"path": str(video)})
            self.assertEqual((again["id"], again["existing"], again["analyzing"]), (pid, True, True))
            self.assertEqual(len(started), 1)

            state = self.wait_active()
            item = state["items"][0]
            self.assertEqual((item["status"], item["project"]["id"]), ("analyzed", pid))
            # Once analysed, importing again opens the existing project.
            done = self.post("/api/gallery/import", {"path": str(video)})
            self.assertEqual((done["id"], done["existing"], done["analyzing"]), (pid, True, False))
            self.assertEqual(len(started), 1)

    def test_failed_import_reports_reason(self):
        media = self.root / "media"
        video = write(media / "bad.mp4", b"v" * 100)
        self.post("/api/gallery/folders", {"path": str(media)})
        self.wait_active()
        def fail_start(project_id, src):
            server.status[project_id] = dict(percent=-1, text="回合识别失败：请检查视频和可用空间")
        with patch.object(server, "start_gallery_import", side_effect=fail_start):
            result = self.post("/api/gallery/import", {"path": str(video)})
            state = self.wait_active()
            item = state["items"][0]
            self.assertEqual(item["status"], "unanalyzed")
            self.assertEqual(item["error"], "回合识别失败：请检查视频和可用空间")
            # The failure is reported once and does not wedge further attempts.
            state = json.loads(self.request("/api/gallery")[2])
            self.assertIsNone(state["items"][0]["error"])

    def test_single_argument_importer_adopts_returned_id(self):
        media = self.root / "media"
        video = write(media / "one.mp4", b"v" * 100)
        self.post("/api/gallery/folders", {"path": str(media)})
        self.wait_active()
        def single(src):
            time.sleep(0.1)
            d = v.DATA / ("f" * 32)
            d.mkdir(exist_ok=True)
            v.save(d / "analysis.json", dict(name=src.name, duration=5, fps=30, size=[1280, 720],
                                             quality="proxy", sourcePath=str(src), rallies=[]))
            return "f" * 32
        with patch.object(server, "start_gallery_import", single):
            result = self.post("/api/gallery/import", {"path": str(video)})
            self.assertEqual(result["id"], "f" * 32)
            state = self.wait_active()
            self.assertEqual(state["items"][0]["project"]["id"], "f" * 32)


if __name__ == "__main__":
    unittest.main()
