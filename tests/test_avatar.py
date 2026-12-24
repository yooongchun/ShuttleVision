"""Cartoon avatar masking for tracked players: geometry, planning and export."""

import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle import server
from shuttle.core import vision as v, workflow
from shuttle.engines import annotated, avatar


def joints(cx=900.0, cy=340.0, torso=80.0, face_conf=0.9):
    """Synthetic 17-joint pose row; shoulders above hips, face around (cx, cy)."""
    row = [[cx, cy, face_conf] for _ in range(5)]
    shoulder_y = cy + torso * 0.42
    hip_y = shoulder_y + torso
    row += [[cx, shoulder_y, 0.9]] * 2
    row += [[cx, shoulder_y + torso * 0.3, 0.9]] * 4
    row += [[cx, hip_y, 0.9]] * 2
    row += [[cx, hip_y + torso * 0.5, 0.9]] * 4
    return row


class AvatarGeometryTests(unittest.TestCase):
    def test_normalize_scope(self):
        self.assertIsNone(avatar.normalize_scope(None))
        self.assertIsNone(avatar.normalize_scope(False))
        self.assertEqual(avatar.normalize_scope(True), "far")
        self.assertEqual(avatar.normalize_scope("far"), "far")
        self.assertEqual(avatar.normalize_scope("all"), "all")
        self.assertEqual(avatar.normalize_scope({"scope": "all"}), "all")
        self.assertIsNone(avatar.normalize_scope({"scope": None}))
        for bad in ("near", 1, {"scope": "x"}, [1]):
            with self.assertRaises(ValueError):
                avatar.normalize_scope(bad)

    def test_head_anchor_uses_face_keypoints_and_falls_back_to_torso(self):
        cx, cy, r = avatar.head_anchor(joints(900, 340, 80, 0.9))
        self.assertAlmostEqual(cx, 900, delta=0.5)
        self.assertAlmostEqual(cy, 340, delta=0.5)
        self.assertAlmostEqual(r, 24, delta=0.5)
        # Low-confidence face keypoints (back of the head) use the shoulder/hip axis.
        bx, by, br = avatar.head_anchor(joints(900, 340, 80, 0.05))
        self.assertAlmostEqual(by, 340, delta=1.0)
        self.assertAlmostEqual(br, 24, delta=0.5)
        # Stray face keypoints far from the body are ignored.
        stray = joints(900, 340, 80, 0.9)
        for i in range(5):
            stray[i] = [100, 100, 0.9]
        sx, sy, _ = avatar.head_anchor(stray)
        self.assertAlmostEqual(sx, 900, delta=1.0)
        self.assertAlmostEqual(sy, 340, delta=1.0)
        self.assertIsNone(avatar.head_anchor(joints(torso=2)))
        self.assertIsNone(avatar.head_anchor(None))

    def test_plan_filters_far_side_and_interpolates_short_gaps(self):
        near = {
            "tracks": [
                [[f, 0.0, -4.0, 0, joints(500, 300, 80)] for f in range(10)],
                [[f, 0.0, 4.0, 0, joints(900, 300, 40)] for f in range(10) if f not in (4, 5)],
            ]
        }
        far = avatar.plan(near, "far", 30)
        all_boxes = avatar.plan(near, "all", 30)
        self.assertEqual(sorted(far), list(range(10)))
        self.assertEqual(sorted(all_boxes), list(range(10)))
        self.assertEqual(len(far[4]), 1)
        self.assertEqual(far[4][0][0], far[3][0][0] + (far[6][0][0] - far[3][0][0]) / 3)
        self.assertEqual(len(all_boxes[4]), 2)
        # Rows without confident pose data are skipped rather than guessing.
        broken = {"tracks": [[[0, 0, 4, 0, None], [1, 0, 4, 0, joints(900, 300, 1)]]]}
        self.assertEqual(avatar.plan(broken, "all", 30), {})

    def test_plan_splits_long_gaps(self):
        pose = {"tracks": [[[0, 0, 4, 0, joints(900, 300, 40)], [60, 0, 4, 0, joints(900, 300, 40)]]]}
        boxes = avatar.plan(pose, "far", 30)
        self.assertEqual(sorted(boxes), [0, 60])

    def test_draw_paints_avatar_and_scales_to_output_width(self):
        image = v.np.full((720, 1280, 3), 10, v.np.uint8)
        avatar.draw(image, [(640, 360, 30)])
        self.assertNotEqual(image[360, 640].tolist(), [10, 10, 10])
        self.assertEqual(image[10, 10].tolist(), [10, 10, 10])
        self.assertEqual(image[700, 1200].tolist(), [10, 10, 10])
        # At 2x width the box scales with the frame.
        big = v.np.full((1440, 2560, 3), 10, v.np.uint8)
        avatar.draw(big, [(640, 360, 30)])
        self.assertNotEqual(big[720, 1280].tolist(), [10, 10, 10])
        self.assertEqual(big[720, 300].tolist(), [10, 10, 10])


class AvatarExportTests(unittest.TestCase):
    def project(self, root, *, pose=True, doubles=False):
        d = root / "sample"
        d.mkdir()
        rows = [dict(start=0, end=1, winner="", land=None, verified=False, uid="r1", selected=True)]
        corners = [[360, 150], [920, 150], [1200, 650], [80, 650]] if pose else None
        info = dict(
            name="match", duration=1, height=720, width=1280, fps=30, doubles=doubles,
            corners=corners, camera=[], rallies=rows, points=[], xyz=[], cuts=[],
            quality="compact", size=[1280, 720],
        )
        v.save(d / "analysis.json", workflow.prepare(info, has_pose=pose))
        if pose:
            row = joints(900, 300, 40)
            tracks = [[[f, 0.0, -4.0, 0, row] for f in range(30)],
                      [[f, 0.0, 4.0, 0, row] for f in range(30)]]
            v.save(d / "players.json", dict(corners=corners, doubles=doubles, camera=[], tracks=tracks))
        return d

    def test_export_passes_avatar_boxes_for_overlay_and_pure_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self.project(Path(tmp))
            with patch("shuttle.engines.annotated.encode") as encode, patch.object(v, "ff"):
                server.export(d, overlay=True, layers=["bones"], avatar="far")
                boxes = encode.call_args.kwargs["avatar"]
                self.assertEqual(len(boxes[0]), 1)
                self.assertEqual(encode.call_args.args[2]["layers"], ["bones"])
                server.export(d, overlay=False, avatar="all")
                self.assertEqual(len(encode.call_args.kwargs["avatar"][0]), 2)
                self.assertEqual(encode.call_args.args[2]["layers"], [])
                server.export(d, overlay=True, layers=["ball"], avatar=None)
                self.assertIsNone(encode.call_args.kwargs["avatar"])

    def test_collection_export_masks_each_project_with_its_own_avatar_boxes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = self.project(root)
            (root / "second").mkdir()
            b = self.project(root / "second")
            cd = root / "col"
            from shuttle.core import collection

            saved = collection.save_collection(cd, dict(name="合集", items=[
                dict(project="sample", rally="r1"),
            ]))
            with (
                patch.object(v, "DATA", root),
                patch("shuttle.engines.annotated.encode") as encode,
                patch("shuttle.server._concat_clips"),
            ):
                server.export_collection(cd, overlay=True, layers=["bones"], avatar="far")
                self.assertEqual(len(encode.call_args.kwargs["avatar"][0]), 1)
                self.assertIn("avatar", encode.call_args.kwargs)
            self.assertIsNotNone(saved)
            self.assertIsNotNone(b)
            del a

    def test_export_rejects_invalid_scope_and_missing_or_stale_pose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = self.project(root)
            with self.assertRaisesRegex(ValueError, "打码范围"):
                server.export(d, overlay=True, avatar="near")
            with patch.object(v, "ff"):
                # Calibration changes invalidate the stored pose for masking.
                info = json.loads((d / "analysis.json").read_text(encoding="utf8"))
                info["corners"] = [[361, 151], [921, 151], [1201, 651], [81, 651]]
                v.save(d / "analysis.json", info)
                with self.assertRaisesRegex(ValueError, "姿态分析"):
                    server.export(d, overlay=True, avatar="far")
            (root / "other").mkdir()
            d2 = self.project(root / "other", pose=False)
            with self.assertRaisesRegex(ValueError, "姿态分析"):
                server.export(d2, overlay=True, avatar="far")

    def test_http_render_forwards_avatar_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.project(root)
            http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                with (
                    patch.object(v, "DATA", root),
                    patch.object(server, "HOST", f"127.0.0.1:{http.server_port}"),
                    patch("shuttle.engines.annotated.encode") as encode,
                    patch.object(v, "ff"),
                ):
                    connection = HTTPConnection("127.0.0.1", http.server_port, timeout=30)
                    try:
                        options = {"layers": ["bones"], "avatar": "all"}
                        connection.request(
                            "POST", "/sample/render", body=json.dumps(options),
                            headers={"X-Shuttle": "1", "X-Selected": "1"},
                        )
                        response = connection.getresponse()
                        body = response.read()
                    finally:
                        connection.close()
                    self.assertEqual(response.status, 200, body)
                    self.assertEqual(len(encode.call_args.kwargs["avatar"][0]), 2)
            finally:
                http.shutdown()
                http.server_close()

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_encode_paints_avatar_on_real_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "source.mp4"
            v.ff([
                "-f", "lavfi", "-i", "color=black:size=1280x720:rate=30:duration=1",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", src,
            ])
            rows = [dict(start=0, end=1, land=None, verified=False)]
            info = dict(fps=30, duration=1, size=[1280, 720], height=720,
                        corners=None, points=[], xyz=[], rallies=rows, layers=[])
            boxes = {f: [(640.0, 360.0, 30.0)] for f in range(30)}
            out = folder / "avatar.mp4"
            annotated.encode(src, out, info, crf=16, avatar=boxes)
            cap = v.capture(out)
            try:
                cap.set(v.cv.CAP_PROP_POS_FRAMES, 10)
                ok, image = cap.read()
            finally:
                cap.release()
            self.assertTrue(ok)
            self.assertGreater(int(image[360, 640].max()), 60)


if __name__ == "__main__":
    unittest.main()
