import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.core import analysis, scoring, flights, camera, inference, vision
from shuttle.engines import players
from shuttle.core.vision import cv, np, COURT, segment


class UpgradeTests(unittest.TestCase):
    def test_fallback(self):
        with (
            patch.dict("os.environ", SHUTTLE_DEVICE="gpu"),
            patch.object(inference.Network, "_openvino", side_effect=ImportError()),
            patch.object(inference.Network, "_opencv", return_value=lambda x: x + 1),
        ):
            net = inference.Network(b"", cv)
            net.setInput(np.zeros((1, 1)))
            self.assertEqual(net.forward()[0, 0], 1)

    def test_match_and_switch(self):
        def scores(text, initial=(0, 0), target=11):
            return scoring.timeline(
                {"rallies": [dict(winner=w) for w in text], "initial": initial, "target": target}
            )

        rows = scores("A" * 22 + "A" * 6 + "B" * 5)
        self.assertEqual(rows[11]["before"]["games"], [1, 0])
        self.assertTrue(rows[11]["before"]["swapped"])
        self.assertEqual(rows[-1]["after"]["games"], [2, 1])
        self.assertEqual(scores("A", (20, 20), 21)[0]["after"]["games"], [0, 0])
        self.assertEqual(scores("A", (29, 29), 21)[0]["after"]["games"], [1, 0])
        self.assertEqual(scores("A", (20, 20), 15)[0]["after"]["games"], [1, 0])
        self.assertEqual(scores("?-")[1]["after"]["unknown"], 1)

    def test_brief_shake_not_a_cut(self):
        pts = [[f, 100 + f, 200, 0] for f in range(45) if f not in range(20, 24)]
        a = dict(points=pts, cuts=list(range(20, 24)), duration=2, height=720, audio=[], fps=30)
        self.assertEqual(len(segment(a)), 1)
        a["cuts"] = list(range(20, 29))
        self.assertEqual(len(segment(a)), 2)
        # The same footage at 60 fps: twice the frames, and every frame span doubles
        # with them, so the rally boundaries land on the same seconds.
        fast = dict(
            points=[[2 * f, 100 + f, 200, 0] for f in range(45) if f not in range(20, 24)],
            cuts=list(range(40, 48)),
            duration=2,
            height=720,
            audio=[],
            fps=60,
        )
        self.assertEqual(len(segment(fast)), 1)
        fast["cuts"] = list(range(40, 58))
        self.assertEqual(len(segment(fast)), 2)
        for slow, quick in zip(segment(a), segment(fast)):
            self.assertAlmostEqual(slow["start"], quick["start"], places=2)
            self.assertAlmostEqual(slow["end"], quick["end"], places=2)

    def test_camera(self):
        mats = camera.matrices(
            dict(duration=1, fps=30, camera=[[0, 1, 0, 0, 0, 1, 0], [20, 1, 0, 100, 0, 1, 50]])
        )
        np.testing.assert_allclose(camera.unwarp(mats, 10, [100, 100]), [50, 75])
        im = np.zeros((720, 1280, 3), np.uint8)
        self.assertIsNone(camera.propose(im))
        H = cv.getPerspectiveTransform(
            np.float32(COURT), np.float32([[445, 300], [835, 300], [1200, 665], [80, 665]])
        )

        def line(a, b):
            cv.line(
                im,
                *cv.perspectiveTransform(np.float32([[a, b]]), H)[0].astype(int),
                (255, 255, 255),
                3,
            )

        for x in [-3.05, -2.59, 2.59, 3.05]:
            line([x, 6.7], [x, -6.7])
        for y in [-6.7, -5.94, -1.98, 1.98, 5.94, 6.7]:
            line([-3.05, y], [3.05, y])
        self.assertGreater(camera.propose(im)["support"], 0.7)

    def test_motion_gaps(self):
        rows = [[f, 0, -3, 0] for f in range(10)] + [[f, 2, -3, 0] for f in range(20, 30)]
        metric = analysis.metric(rows, [], 0, False, 30)
        self.assertEqual(metric["distance"], 0)
        self.assertEqual(metric["seconds"], 0.4)
        self.assertEqual(sum(map(len, metric["bins"])), 20)

    def test_flight_guard(self):
        xyz = {i: [0, -3 + i * 0.3, 2] for i in range(21)}
        first = [0, 0, 9, 0, -3, 2]
        last = [20, 1, 10, 0, 3, 2]
        self.assertEqual(flights.describe(first, last, xyz, set(xyz), set(), 30)["speed"], 32.4)
        self.assertIsNone(flights.describe(first, last, xyz, set(xyz), {10}, 30)["speed"])
        self.assertIsNone(flights.describe(first, last, xyz, {1, 2}, set(), 30)["speed"])

    def test_launch_speed(self):
        from shuttle.core import vision

        corners = [[360, 150], [920, 150], [1200, 650], [80, 650]]
        H, z = vision.geometry(corners, 720)
        start = np.array([0.0, -4.0, 2.2])
        velocity = np.array([1.0, 25.0, 2.0])  # 90.4 km/h
        k = 0.2 * np.linalg.norm(velocity)

        def pixel(i):
            t = i / 30
            q = start + velocity * np.log1p(k * t) / k - np.array([0, 0, 4.4]) * t * t
            uv = H @ [q[0], q[1], 1] + z * q[2]
            return (*(uv[:2] / uv[2]), 7)

        obs = {100 + i: pixel(i) for i in range(9)}
        event = [100, 0, 9, *start]
        speed = flights.launch_speed(event, None, 200, obs, set(), (H, z), 30)
        self.assertAlmostEqual(speed, 90, delta=9)
        # Too few outgoing samples, a cut, or no calibration: no number at all.
        few = {f: obs[f] for f in (100, 101, 102)}
        self.assertIsNone(flights.launch_speed(event, None, 200, few, set(), (H, z), 30))
        self.assertIsNone(flights.launch_speed(event, None, 200, obs, {100}, (H, z), 30))
        self.assertIsNone(flights.launch_speed(event, None, 200, obs, set(), None, 30))

    def test_inferred_winner(self):
        from shuttle.core import vision

        def judge(xyz, winner="", land=None, verified=False):
            info = dict(
                corners=[[360, 150], [920, 150], [1200, 650], [80, 650]],
                height=720,
                duration=10,
                fps=30,
                doubles=False,
                initial=[0, 0],
                cuts=[],
                points=[[100, 640, 400, 0]],
                xyz=[[100, *xyz]],
                rallies=[dict(start=0, end=5, land=land, winner=winner, verified=verified)],
            )
            out = vision.review(info)
            return out["rallies"][0], out["timeline"][0]

        # Low and well inside the far court: near side (A) scores, counted automatically.
        r, t = judge([0.5, 4.0, 0.2])
        self.assertEqual((r["suggestion"], r["confidence"]), ("A", "high"))
        self.assertEqual((t["after"]["a"], t["after"]["estimated"]), (1, 1))
        # Still high in the air: counted, but flagged as a weak inference.
        self.assertEqual(judge([0.5, -4.0, 1.5])[0]["confidence"], "low")
        self.assertEqual(judge([0.5, -4.0, 1.5])[0]["suggestion"], "B")
        # Near the net one camera cannot tell the side: stays open, with a reason.
        r, t = judge([0.5, 1.2, 0.2])
        self.assertEqual(r["suggestion"], "")
        self.assertTrue(r["basis"])
        self.assertEqual(t["after"]["unknown"], 1)
        # Beyond the far baseline: out, so the far side (B) scores.
        self.assertEqual(judge([0.5, 7.5, 0.1])[0]["suggestion"], "B")
        # A manual decision always wins over the inference.
        r, t = judge([0.5, 4.0, 0.2], winner="B")
        self.assertEqual(r["suggestion"], "A")
        self.assertEqual((t["team"], t["after"]["b"], t["after"]["estimated"]), ("B", 1, 0))

    def test_crossing_tracks(self):
        def observations(info, frame, H, z):
            for sign in (-1, 1):
                for i in (0, 1):
                    x = (i * 2 - 1) * (2 - frame * 0.4)
                    j = np.ones((17, 3))
                    j[:, 0] = i
                    yield (
                        1.0,
                        np.array([x, sign * 3]),
                        j,
                        np.array([x * 40, sign * 200 + 100 * i]),
                        100,
                        np.full(3, i * 170.0),
                    )

        with patch.object(players, "candidates", observations):
            tracks = players.associate(dict(doubles=True, cuts=[], fps=30), range(11), None, None)
        self.assertEqual(len(tracks), 4)
        for track in tracks:
            self.assertEqual(len(track), 11)
            self.assertEqual(track[0][1][0, 0], track[10][1][0, 0])
