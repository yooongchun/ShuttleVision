"""Player movement heatmap on the real video and its export layer."""

import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.engines import annotated
from shuttle import server
from shuttle.core import vision as v, workflow


class FootHeatMathTests(unittest.TestCase):
    def test_accumulation_uses_same_grid_as_browser_and_resets_per_rally(self):
        rally = {"uid": "r1", "start": 0.0, "end": 0.5, "land": None}
        floors = [{0: (0.0, 0.0), 1: (0.0, 0.0), 2: (1.0, 0.0)}]
        state = annotated._foot_heat_step(None, floors, rally, 1, 10)
        self.assertEqual(state["peak"], 2 * 5 * 5)
        # Centre (0, 0) maps to grid (90, 170), so rows 33..35 and columns 17..19.
        self.assertEqual(state["blocks"][33, 18], 2 * 5 * 5)
        self.assertEqual(state["blocks"].sum(), 2 * 149)  # radius-7 disk is 149 cells
        self.assertEqual(state["blocks"][34, 18], 2 * 5 * 5)

        # Landing stops accumulation at frame 0; frames after landing do not count.
        landed = {**rally, "land": [0]}
        frozen = annotated._foot_heat_step(None, floors, landed, 1, 10)
        self.assertEqual(frozen["blocks"].sum(), 149)
        self.assertEqual(frozen["peak"], 5 * 5)

        # Seeking backward rebuilds from the rally start.
        rewound = annotated._foot_heat_step(state, floors, rally, 0, 10)
        self.assertEqual(rewound["blocks"].sum(), 149)
        self.assertEqual(rewound["peak"], 5 * 5)

        # A new rally drops prior density.
        next_rally = {"uid": "r2", "start": 0.5, "end": 1.0, "land": None}
        state = annotated._foot_heat_step(state, floors, next_rally, 7, 10)
        self.assertEqual(state["blocks"].sum(), 0)
        self.assertEqual(state["peak"], 0)

    def test_perspective_mapping_matches_floor_projection(self):
        H = v.np.array([[100.0, 0.0, 640.0], [0.0, -100.0, 360.0], [0.0, 0.0, 1.0]])
        matrix = annotated._foot_heat_matrix(H, None, 0, 1280)
        # Block (bx=18, by=34) is centred at x=-4.375+0.25*18=0.125, y=8.375-0.25*34=-0.125.
        p = matrix @ v.np.array([18.0, 34.0, 1.0])
        x, y = p[:2] / p[2]
        self.assertAlmostEqual(x, 640 + 12.5, places=4)
        self.assertAlmostEqual(y, 360 + 12.5, places=4)

    def test_paint_blends_only_heat_blocks_at_replay_alpha(self):
        H = v.np.array([[100.0, 0.0, 640.0], [0.0, -100.0, 360.0], [0.0, 0.0, 1.0]])
        image = v.np.full((720, 1280, 3), 100, v.np.uint8)
        blocks = v.np.zeros((annotated.FOOT_HEAT_BH, annotated.FOOT_HEAT_BW), v.np.int32)
        # Block (18, 34) covers x in [0, 0.25), y in [-0.25, 0).
        blocks[34, 18] = 1
        annotated.foot_heat(annotated.Pen(image), blocks, 1, H, None, 0)
        # Just inside that block: x=650, y=370.
        painted = image[370, 650]
        self.assertNotEqual(painted.tolist(), [100, 100, 100])
        # Adjacent block (17, 34) is untouched, as is the empty background.
        self.assertEqual(image[370, 620].tolist(), [100, 100, 100])
        self.assertEqual(image[100, 100].tolist(), [100, 100, 100])

    def test_empty_heatmap_leaves_frame_untouched(self):
        H = v.np.eye(3)
        image = v.np.full((90, 160, 3), 7, v.np.uint8)
        annotated.foot_heat(
            annotated.Pen(image),
            v.np.zeros((annotated.FOOT_HEAT_BH, annotated.FOOT_HEAT_BW), v.np.int32),
            0,
            H,
            None,
            0,
        )
        self.assertTrue((image == 7).all())


class FootHeatExportTests(unittest.TestCase):
    def make_project(self, root):
        d = root / "sample"
        d.mkdir()
        rows = [dict(start=0, end=1, winner="A", land=None, verified=False)]
        info = dict(
            name="match",
            duration=1,
            corners=None,
            initial=[0, 0],
            height=720,
            rallies=rows,
            points=[],
            xyz=[],
            cuts=[],
            fps=30,
            doubles=False,
        )
        v.save(d / "analysis.json", workflow.prepare(info, has_pose=True))
        return d

    def test_export_layer_accepts_footheat_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = self.make_project(Path(tmp))
            with patch("shuttle.engines.annotated.encode") as encode, patch.object(v, "ff"):
                server.export(d, overlay=True, layers=["footheat", "retain"])
            self.assertEqual(encode.call_args.args[2]["layers"], ["footheat", "retain"])
            with self.assertRaisesRegex(ValueError, "叠加内容"):
                server.export(d, overlay=True, layers=["bogus"])

    def test_render_passes_footheat_layer_through_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_project(root)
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
                        options = {"layers": ["footheat", "retain"], "player": "1", "denoise": False}
                        connection.request(
                            "POST",
                            "/sample/render",
                            body=json.dumps(options),
                            headers={"X-Shuttle": "1", "X-Selected": "1"},
                        )
                        response = connection.getresponse()
                        body = response.read()
                    finally:
                        connection.close()
                    self.assertEqual(response.status, 200, body)
                    self.assertEqual(encode.call_args.args[2]["layers"], options["layers"])
            finally:
                http.shutdown()
                http.server_close()

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_encode_draws_footheat_on_real_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "source.mp4"
            v.ff(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=black:size=1280x720:rate=30:duration=1",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    src,
                ]
            )
            corners = [[360, 150], [920, 150], [1200, 650], [80, 650]]
            rows = [dict(start=0, end=1, land=None, verified=False)]
            info = dict(
                fps=30,
                duration=1,
                size=[1280, 720],
                height=720,
                corners=corners,
                points=[],
                xyz=[],
                rallies=rows,
                layers=["footheat"],
            )
            floors = [{f: (0.0, 0.0) for f in range(30)}]
            out = folder / "footheat.mp4"
            annotated.encode(src, out, info, floors=floors, crf=16)
            self.assertTrue(out.is_file())
            cap = v.capture(out)
            try:
                self.assertAlmostEqual(cap.get(v.cv.CAP_PROP_FPS), 30, delta=1)
                self.assertEqual(int(cap.get(v.cv.CAP_PROP_FRAME_COUNT)), 30)
                ok, frame = cap.read()
                self.assertTrue(ok)
            finally:
                cap.release()
            # Player at court centre projects near image centre; the frame must change there.
            self.assertGreater(int(frame[300:420, 560:720].max()), 30)
            # Corners far from the heat map stay black.
            self.assertLess(int(frame[10, 10].max()), 25)


if __name__ == "__main__":
    unittest.main()
