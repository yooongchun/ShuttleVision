"""Concurrency regression tests: per-project locks and the bounded import queue.

These cover the failure mode where starting several gallery imports serialized on
one global lock and blocked interactive saves/step changes on other projects.
"""

import json
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle import server
from shuttle.core import vision as v, workflow
from shuttle.engines import selected_inference


def project_dir(root, pid, rows):
    d = root / pid
    d.mkdir()
    info = dict(
        name=pid, duration=56, corners=None, initial=[0, 0], height=720,
        rallies=rows, points=[], xyz=[], cuts=[], fps=30, doubles=False,
        quality="compact", size=[1280, 720],
    )
    v.save(d / "analysis.json", workflow.prepare(info, new=True))
    return d


def make_rows():
    # prepare(new=True) selects rallies >= 15 s, so keep every row at 16 s.
    return [dict(uid=f"r{i + 1}", start=t, end=t + 16, selected=True, edited=False,
                 reviewed=False, winner="", land=None, verified=False)
            for i, t in enumerate([0, 18, 36])]


class ConcurrencyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="Shuttle 并发 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.http.server_port
        for change in [
            patch.object(v, "DATA", self.root),
            patch.object(server, "HOST", f"127.0.0.1:{self.port}"),
            patch.object(server, "status", {}),
            patch.object(server, "active_jobs", {}),
        ]:
            change.start()
            self.addCleanup(change.stop)
        self.addCleanup(self.http.server_close)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.shutdown)
        # Make sure no queued work from an earlier test leaks into this one.
        self.addCleanup(self.drain_queue)

    def drain_queue(self):
        for _ in range(200):
            with server._import_queue.mutex:
                empty = not server._import_queue.unfinished_tasks
            if empty:
                return
            time.sleep(0.02)

    def request(self, url, method="GET", body=None, headers=None, timeout=5):
        c = HTTPConnection("127.0.0.1", self.port, timeout=timeout)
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

    def test_interactive_save_not_blocked_by_other_project_import(self):
        rows = make_rows()
        project_dir(self.root, "a" * 32, rows)
        other = self.root / ("b" * 32)
        other.mkdir()
        src = other / "other.mp4"
        src.write_bytes(b"v" * 100)

        started, release = threading.Event(), threading.Event()

        def fake_normalize(src_path, dest, fps, quality):
            started.set()
            release.wait(5)
            dest.write_bytes(b"proxy")

        def run_import():
            with (
                patch.object(server, "sha256_file", return_value="0" * 64),
                patch.object(v, "source_fps", return_value=30.0),
                patch.object(server.media, "dimensions", return_value=[1280, 720]),
                patch.object(v, "normalize", side_effect=fake_normalize),
                patch.object(v, "probe", side_effect=RuntimeError("stop after proxy")),
            ):
                server.analyse(other, "other.mp4", "proxy", source=src)

        worker = threading.Thread(target=run_import, daemon=True)
        worker.start()
        self.assertTrue(started.wait(3), "import did not start")

        # The other project's long import is still running; saving selection on
        # project A must complete immediately.
        before = time.monotonic()
        result = self.post("/" + "a" * 32 + "/selection",
                           dict(revision=0, rallies=rows))
        elapsed = time.monotonic() - before
        self.assertLess(elapsed, 2.0)
        self.assertEqual(result["workflow"]["revision"], 1)
        release.set()
        worker.join(timeout=5)

    def test_two_imports_run_in_parallel_up_to_workers(self):
        entered, release = [], threading.Event()
        lock = threading.Lock()
        both = threading.Semaphore(0)

        def task(name):
            with lock:
                entered.append(name)
            if len(entered) >= server.IMPORT_WORKERS:
                both.release()
            release.wait(5)
            with lock:
                entered.remove(name)

        ids = [f"{i:032x}" for i in range(4)]
        for pid in ids:
            server.enqueue_import(pid, lambda pid=pid: task(pid))

        self.assertTrue(both.acquire(timeout=3), "imports were serialized")
        # Queue is bounded: more projects wait than the worker count.
        self.assertEqual(len(entered), server.IMPORT_WORKERS)
        # Queue positions are reported for waiting projects with percent 0.
        waiting = [pid for pid in ids if pid not in entered]
        self.assertEqual(len(waiting), len(ids) - server.IMPORT_WORKERS)
        for pid in waiting:
            state = server.sync_import_progress(pid)
            self.assertEqual(state["percent"], 0)
            self.assertTrue(state["text"].startswith("排队中"), state)
            self.assertIn("第", state["text"])
        release.set()
        self.drain_queue()
        self.assertEqual(entered, [])

    def test_selection_not_blocked_by_same_project_export(self):
        rows = make_rows()[:2]
        d = project_dir(self.root, "c" * 32, rows)
        holding, release = threading.Event(), threading.Event()

        def long_export():
            with server.project_work_lock(d):
                holding.set()
                release.wait(5)

        worker = threading.Thread(target=long_export, daemon=True)
        worker.start()
        self.assertTrue(holding.wait(3))
        info = server.load(d)
        before = time.monotonic()
        result = self.post("/" + "c" * 32 + "/workflow",
                           dict(step=3, confirm=True,
                                revision=info["workflow"]["revision"]))
        self.assertLess(time.monotonic() - before, 2.0)
        self.assertTrue(result["workflow"]["confirmed"])
        release.set()
        worker.join(timeout=5)

    def test_analyse_selected_does_not_hold_lock_during_inference(self):
        rows = make_rows()[:2]
        d = project_dir(self.root, "d" * 32, rows)
        info = server.load(d)
        workflow.configure(info, dict(step=4, confirm=True, revision=info["workflow"]["revision"]))
        v.save(d / "analysis.json", v.review(info))

        started, release = threading.Event(), threading.Event()

        def blocking_run(project, full_info, kind, report, force_ids=()):
            started.set()
            release.wait(5)
            out = {**full_info, "points": [], "tracking": {"selected": ["r1", "r2"]}}
            return out, None

        results = {}

        def run_inference():
            try:
                server.analyse_selected(d, "job1", "tracknet", None)
            except Exception as exc:  # pragma: no cover - surfaced through assertion
                results["error"] = exc

        with patch.object(selected_inference, "run", side_effect=blocking_run):
            worker = threading.Thread(target=run_inference, daemon=True)
            worker.start()
            self.assertTrue(started.wait(3), "inference did not start")
            # Saving another edit on the same project must not wait for inference.
            before = time.monotonic()
            current = server.load(d)
            saved = self.post("/" + "d" * 32 + "/selection", dict(
                revision=current["workflow"]["revision"],
                rallies=current["rallies"],
            ))
            self.assertLess(time.monotonic() - before, 2.0)
            release.set()
            worker.join(timeout=5)
        self.assertNotIn("error", results)
        final = server.load(d)
        # Inference finishing must not discard the edit made while it was running.
        self.assertEqual(final["workflow"]["revision"], saved["workflow"]["revision"])
        self.assertIn("tracknet", final["workflow"]["coverage"])
        self.assertEqual(server.status.get("job1", {}).get("percent"), 100)


if __name__ == "__main__":
    unittest.main()
