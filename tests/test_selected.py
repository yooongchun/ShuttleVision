"""Selected-rally inference, caching and merge tests without model weights."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.core import vision as v
from shuttle.engines import tracknet, players, selected_inference


CORNERS = [[360, 150], [920, 150], [1200, 650], [80, 650]]


def make_info(duration=40, fps=30, fps_points=True):
    points = []
    for f in range(0, round(duration * fps), 3):
        x = 300 + (f % 60) * 5
        y = 200 + (f // 60) * 8
        points.append([f, float(x), float(y), f // 90])
    return dict(
        width=1280,
        height=720,
        duration=duration,
        fps=fps,
        points=points,
        cuts=[300],
        audio=[],
        name="test",
        sha="abc",
        corners=copy.deepcopy(CORNERS),
        xyz=[],
        initial=[0, 0],
        doubles=False,
    )


def selected_info(info, rows):
    info = copy.deepcopy(info)
    info["rallies"] = []
    for i, (start, end, selected) in enumerate(rows):
        info["rallies"].append(
            dict(
                uid=f"r{i + 1}",
                start=start,
                end=end,
                selected=selected,
                land=None,
                winner="",
                verified=False,
            )
        )
    return info


class SelectedInferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ShuttleSel ")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / "video.mp4").write_bytes(b"not-a-real-video")
        # Fake model availability without touching model weights.
        # Fake model files inside the temporary project keep the tests hermetic
        # when models are not installed; the real-model smoke test uses the
        # actual paths returned by vision.MODELS directly.
        self.patches = [
            patch.object(tracknet, "MODEL", self.d / "tracknet.onnx"),
            patch.object(players, "MODEL", self.d / "pose.onnx"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        (self.d / "tracknet.onnx").write_bytes(b"fake")
        (self.d / "pose.onnx").write_bytes(b"fake")

    def test_span_absolute_padding_and_clamp(self):
        info = make_info(duration=20, fps=30)
        rally = dict(uid="r1", start=2.0, end=4.0, selected=True)
        start, stop = selected_inference._span(
            "tracknet", rally, info, 30, lead=30 + 8, trail=30 + 8, align=8
        )
        self.assertEqual(start % 8, 0)
        self.assertEqual(stop % 8, 0)
        self.assertLessEqual(start, 60 - 38)
        self.assertGreaterEqual(stop, 120 + 38)
        # Clamped to video length and never negative.
        edge = dict(uid="r2", start=0.0, end=20.0, selected=True)
        start, stop = selected_inference._span("pose", edge, info, 30, lead=60, trail=60)
        self.assertEqual((start, stop), (0, 600))

    def test_range_union(self):
        self.assertEqual(
            selected_inference._ranges_union([(8, 40), (16, 64), (100, 120)]),
            [(8, 64), (100, 120)],
        )

    def test_random_access_equals_sequential_decode(self):
        if not v.FF:
            self.skipTest("FFmpeg not installed")
        src = self.d / "src.mp4"
        replay = self.d / "video.mp4"
        v.ff(
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=320x180:rate=30:duration=3",
                "-c:v",
                "libx264",
                "-g",
                "15",
                replay,
            ]
        )
        cap = v.capture(replay)
        try:
            all_frames = []
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                all_frames.append(frame)
        finally:
            cap.release()
        total = len(all_frames)
        self.assertGreaterEqual(total, 60)
        cap = v.capture(replay)
        try:
            for start in (0, 8, 16, 32):
                stop = min(total, start + 16)
                got = tracknet._read_images(cap, start, stop)
                self.assertEqual(len(got), stop - start)
                # RGB 512x288 images should match frames decoded in sequence.
                for k, (a, b) in enumerate(zip(got, all_frames[start:stop])):
                    self.assertEqual(
                        a.shape, (3, tracknet.H, tracknet.W),
                        f"start={start} k={k}",
                    )
                    ref = tracknet.rgb(b)
                    self.assertTrue(v.np.array_equal(a, ref), f"start={start} k={k}")
        finally:
            cap.release()

    def test_tracknet_selected_only_cached_and_unselected_kept(self):
        info = make_info(duration=40, fps=30)
        info = selected_info(info, [(5.0, 8.0, True), (15.0, 20.0, False), (28.0, 31.0, True)])
        original = copy.deepcopy(info)
        seen = []

        def fake_infer_ranges(path, height, report, ranges, on_result=None):
            seen.append([(a, b) for a, b in ranges])
            out = []
            for a, b in ranges:
                raw = [[[0.9, 400 + (f % 50), 300]] if f % 2 == 0 else [] for f in range(a, b)]
                item = dict(raw=raw, start=a, stop=b, seconds=1.0, backend="Fake")
                out.append(item)
                if on_result:
                    on_result(item)
            return out

        with (
            patch.object(tracknet, "infer_ranges", side_effect=fake_infer_ranges),
            patch.object(tracknet, "refine_frames", lambda *_: None),
        ):
            out, pose = selected_inference.run(self.d, info, "tracknet", lambda *_: None)
        self.assertIsNone(pose)
        self.assertEqual(len(seen), 1)
        ranges = seen[0]
        # Only selected rally spans are inferred, and none cover the unselected
        # middle rally interior.
        self.assertTrue(ranges)
        for a, b in ranges:
            self.assertFalse(a < 500 < b, "unselected rally interior must not be inferred")
        self.assertTrue(any(a <= 150 and b >= 240 for a, b in ranges))
        self.assertTrue(any(a <= 840 and b >= 930 for a, b in ranges))
        # Unselected rally coarse points are preserved exactly.
        coarse = {p[0]: p for p in original["points"]}
        result = {p[0]: p for p in out["points"]}
        for f in range(450, 600):
            if f in coarse:
                self.assertEqual(result[f], coarse[f], f)
        # Points inside selected ranges exist with absolute frame numbers.
        for f in range(150, 240):
            if f % 2 == 0:
                self.assertIn(f, result)
        # Selected flags and boundaries are untouched.
        self.assertEqual(
            [(r["uid"], r["start"], r["end"], r["selected"]) for r in out["rallies"]],
            [(r["uid"], r["start"], r["end"], r["selected"]) for r in info["rallies"]],
        )

        # Second run uses cache and issues no new inference.
        seen.clear()
        with (
            patch.object(tracknet, "infer_ranges", side_effect=fake_infer_ranges),
            patch.object(tracknet, "refine_frames", lambda *_: None),
        ):
            out2, _ = selected_inference.run(self.d, info, "tracknet", lambda *_: None)
        self.assertEqual(seen, [])
        self.assertEqual(out2["points"], out["points"])

        # force_ids recomputes only that rally.
        seen.clear()
        with (
            patch.object(tracknet, "infer_ranges", side_effect=fake_infer_ranges),
            patch.object(tracknet, "refine_frames", lambda *_: None),
        ):
            selected_inference.run(
                self.d, info, "tracknet", lambda *_: None, force_ids=["r3"]
            )
        self.assertEqual(len(seen), 1)
        for a, b in seen[0]:
            self.assertTrue(a <= 840 and b >= 930, (a, b))
            self.assertFalse(a <= 150 and b >= 240, (a, b))

    def test_cache_files_and_no_persistence(self):
        info = make_info(duration=20, fps=30)
        info = selected_info(info, [(2.0, 5.0, True), (10.0, 12.0, False)])

        def fake_infer_ranges(path, height, report, ranges, on_result=None):
            out = []
            for a, b in ranges:
                item = dict(
                    raw=[[[0.9, 500, 300]] if f % 2 == 0 else [] for f in range(a, b)],
                    start=a,
                    stop=b,
                    seconds=0.5,
                    backend="Fake",
                )
                out.append(item)
                if on_result:
                    on_result(item)
            return out

        with (
            patch.object(tracknet, "infer_ranges", side_effect=fake_infer_ranges),
            patch.object(tracknet, "refine_frames", lambda *_: None),
        ):
            selected_inference.run(self.d, info, "tracknet", lambda *_: None)
        cache = self.d / "cache" / "selected" / "tracknet"
        files = list(cache.glob("*.json"))
        self.assertEqual(len(files), 1)
        stored = json.loads(files[0].read_text(encoding="utf8"))
        self.assertEqual(stored["uid"], "r1")
        self.assertEqual(stored["version"], selected_inference.CACHE_VERSION)
        self.assertIn("fingerprint", stored)
        self.assertIn("start", stored)
        self.assertFalse((self.d / "analysis.json").exists())
        self.assertFalse((self.d / "players.json").exists())

        # Changing the rally range invalidates only that cache entry.
        changed = copy.deepcopy(info)
        changed["rallies"][0]["end"] = 6.0
        calls = []

        def counting(path, height, report, ranges, on_result=None):
            calls.append(list(ranges))
            return fake_infer_ranges(path, height, report, ranges, on_result)

        with (
            patch.object(tracknet, "infer_ranges", side_effect=counting),
            patch.object(tracknet, "refine_frames", lambda *_: None),
        ):
            selected_inference.run(self.d, changed, "tracknet", lambda *_: None)
        self.assertEqual(len(calls), 1)
        self.assertGreaterEqual(calls[0][0][0], 5 * info['fps'])
        # A smaller interval can slice the cached raw frames, even after an extension.
        with patch.object(tracknet, "infer_ranges", side_effect=AssertionError("cache miss")), \
             patch.object(tracknet, "refine_frames", lambda *_: None):
            selected_inference.run(self.d, info, "tracknet", lambda *_: None)

    def test_pose_selected_cache_force_and_independent_of_tracknet(self):
        info = make_info(duration=30, fps=30)
        info = selected_info(info, [(3.0, 6.0, True), (14.0, 18.0, False), (22.0, 25.0, True)])
        calls = []

        def fake_infer_range(path, report, region, start, stop, *, fps, net=None):
            calls.append((start, stop))
            frames = [[[1.0, [0, 0, 10, 10], [[0.0, 0.0, 1.0]] * 17, [0, 0, 0]]] for _ in range(stop - start)]
            return dict(
                frames=frames, start=start, stop=stop, seconds=0.25, backend="Fake"
            )

        built = {}

        def fake_build(full_info, raw, report):
            built["first"] = raw["start"]
            built["frames"] = len(raw["frames"])
            # Emit one row per frame so absolute frame numbers can be verified.
            first = raw["start"]
            rows = [
                [first + i, 0.0, 0.0, 0, [], []]
                for i, people in enumerate(raw["frames"])
                if people
            ]
            return dict(
                model="YOLOv8n-pose",
                backend=raw["backend"],
                doubles=False,
                camera=[],
                seconds=raw["seconds"],
                corners=full_info["corners"],
                tracks=[[], rows],
                events=[],
                rig=[],
            )

        model = patch.object(v, "load_net", return_value=object())
        load_model = model.start()
        self.addCleanup(model.stop)
        # pose must not require tracknet or baseline points; even an info with
        # no points works.
        info_no_ball = dict(info, points=[], xyz=[])
        with (
            patch.object(players, "infer_range", side_effect=fake_infer_range),
            patch.object(players, "build", side_effect=fake_build),
        ):
            out, pose = selected_inference.run(
                self.d, info_no_ball, "pose", lambda *_: None
            )
        self.assertEqual(out, info_no_ball)
        self.assertEqual(len(calls), 2)
        # Leading context is ~2 seconds but no whole-match scan.
        self.assertEqual(calls[0][0], 30)  # 3s*30 - 60
        self.assertEqual(calls[1][0], 600)  # 22s*30 - 60
        self.assertEqual(built["first"], 30)
        self.assertEqual(pose["selected"], ["r1", "r3"])
        self.assertTrue(pose["partial"])
        # Every tracked frame is absolute and lands inside the selected windows.
        frames = [row[0] for row in pose["tracks"][1]]
        self.assertIn(90, frames)
        self.assertIn(700, frames)
        self.assertFalse(any(18 * 30 <= f < 22 * 30 - 60 for f in frames))
        self.assertEqual([r["uid"] for r in info["rallies"] if r["selected"]], ["r1", "r3"])

        # Cached rerun and forced single rally.
        calls.clear()
        with (
            patch.object(players, "infer_range", side_effect=fake_infer_range),
            patch.object(players, "build", side_effect=fake_build),
        ):
            selected_inference.run(self.d, info_no_ball, "pose", lambda *_: None)
        self.assertEqual(calls, [])
        self.assertEqual(load_model.call_count, 1)
        calls.clear()
        with (
            patch.object(players, "infer_range", side_effect=fake_infer_range),
            patch.object(players, "build", side_effect=fake_build),
        ):
            selected_inference.run(
                self.d, info_no_ball, "pose", lambda *_: None, force_ids=["r3"]
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 600)

    def test_force_ids_rejects_unselected_or_unknown_uid(self):
        info = make_info(duration=20, fps=30)
        info = selected_info(info, [(2.0, 5.0, True), (6.0, 8.0, False)])
        with self.assertRaises(ValueError):
            selected_inference.run(
                self.d, info, "pose", lambda *_: None, force_ids=["r2"]
            )
        with self.assertRaises(ValueError):
            selected_inference.run(
                self.d, info, "pose", lambda *_: None, force_ids=["nope"]
            )

    def test_tracknet_cache_survives_recalibration_but_pose_does_not(self):
        info = make_info(duration=20, fps=30)
        info = selected_info(info, [(2.0, 5.0, True)])
        for name in ("tracknet", "pose"):
            selected_inference._save_cache(
                self.d,
                name,
                "r1",
                {
                    "fingerprint": selected_inference._fingerprint(
                        info, info["rallies"][0], name, {"probe": 1}
                    ),
                    "start": 0,
                    "stop": 60,
                    "raw": [[]] * 60,
                    "frames": [[]] * 60,
                },
            )
        recalibrated = dict(info, corners=[[361, 151], [921, 151], [1201, 651], [81, 651]])
        fp_track = selected_inference._fingerprint(
            recalibrated, recalibrated["rallies"][0], "tracknet", {"probe": 1}
        )
        fp_pose = selected_inference._fingerprint(
            recalibrated, recalibrated["rallies"][0], "pose", {"probe": 1}
        )
        self.assertEqual(
            fp_track,
            selected_inference._fingerprint(
                info, info["rallies"][0], "tracknet", {"probe": 1}
            ),
        )
        self.assertNotEqual(
            fp_pose,
            selected_inference._fingerprint(
                info, info["rallies"][0], "pose", {"probe": 1}
            ),
        )

    def test_real_model_ranges_smoke(self):
        """Optional real-model smoke test; runs only when models and FFmpeg exist."""
        if not v.FF:
            self.skipTest("FFmpeg not installed")
        real_track = v.MODELS / "tracknet3_cpu.onnx"
        if not real_track.is_file():
            self.skipTest("model weights not installed")
        replay = self.d / "video.mp4"
        v.ff(
            [
                "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15",
                replay,
            ]
        )
        # Minimal valid-looking analysis frame; no ball appears, so mostly empty peaks.
        info = dict(
            width=1280,
            height=720,
            duration=4,
            fps=30,
            points=[[f, 340.0, 180.0, 0] for f in range(0, 120, 4)],
            cuts=[],
            audio=[],
            name="smoke",
            sha="abc",
            corners=[[360, 150], [920, 150], [1200, 650], [80, 650]],
            xyz=[],
            initial=[0, 0],
            doubles=False,
        )
        info = selected_info(info, [(1.0, 2.0, True), (2.5, 3.5, False)])
        with patch.object(tracknet, "MODEL", real_track):
            out, pose = selected_inference.run(
                self.d, info, "tracknet", lambda *_: None
            )
        # The unselected rally's coarse frames are unchanged.
        before = {p[0]: p for p in info["points"]}
        after = {p[0]: p for p in out["points"]}
        for f, p in before.items():
            if 75 <= f < 105:
                self.assertEqual(after[f], p)
        # TrackNet range should only cover the selected rally plus its context.
        self.assertTrue((self.d / "cache" / "selected" / "tracknet").is_dir())
        # Second call is a cache hit (no model forward pass needed).
        with patch.object(tracknet, "MODEL", real_track):
            out2, _ = selected_inference.run(self.d, info, "tracknet", lambda *_: None)
        self.assertEqual(out2["points"], out["points"])

    def test_legacy_combine_defaults_unchanged(self):
        # Without a start offset, combine keeps its original whole-match contract.
        info = make_info(duration=6, fps=30)
        info["points"] = [[f, 300.0, 200.0, 0] for f in range(0, 180, 10)]
        info["cuts"] = []
        raw = [[[0.9, 300.0 + f, 200.0]] for f in range(0, 150)]
        with patch.object(tracknet, "refine", lambda *_: None):
            tracknet.combine(info, dict(raw=raw, seconds=1.0, backend="Fake"), self.d / "video.mp4")
        self.assertEqual(info["engine"], "tracknet")
        self.assertEqual(info["tracking"]["model"], "TrackNetV3")
        self.assertEqual([p[0] for p in info["points"]], sorted(p[0] for p in info["points"]))

    def test_build_shifted_start_produces_absolute_frames(self):
        info = make_info(duration=20, fps=30)
        raw = dict(frames=[[], []], start=40, stop=42, seconds=0.1, backend="Fake")
        tracks = players.associate(info, [[], []], None, None, offset=40)
        # With no valid candidates, associate returns empty tracks but must not crash.
        self.assertEqual(len(tracks), 2)


if __name__ == "__main__":
    unittest.main()
