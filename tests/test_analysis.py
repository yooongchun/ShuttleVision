"""Smoke tests using generated inputs; no private recordings or model weights."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import vision as v
import tracknet
import players


class AnalysisTests(unittest.TestCase):
    def test_calibrated_court(self):
        corners = [[360, 150], [920, 150], [1200, 650], [80, 650]]
        H, _ = v.geometry(corners, 720)
        for p, expected in zip(corners, v.COURT):
            self.assertEqual(v.on_floor(H, *p), expected)
        with self.assertRaises(ValueError):
            v.geometry(corners[:2] + corners[2:][::-1], 720)

    def test_cut_splits_flights(self):
        raw = [[[0.9, 50 + 15 * f, 100]] for f in range(12)]
        tracks = tracknet.new_tracks(raw, [6], 30)
        self.assertNotIn(6, tracks)
        self.assertNotEqual(tracks[5][3], tracks[7][3])

    def test_no_interpolation_across_cut(self):
        track = {i: [v.np.zeros(2), v.np.ones((17, 3)), False] for i in (0, 1, 2, 4, 5, 6)}
        players.smooth(track, {3}, 30)
        self.assertNotIn(3, track)

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_video_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / "source.mp4"
            replay = path / "video.mp4"
            for rate in (30, 60):
                with self.subTest(rate=rate):
                    v.ff(
                        [
                            "-f",
                            "lavfi",
                            "-i",
                            f"color=black:size=320x180:rate={rate}:duration=1",
                            "-c:v",
                            "libx264",
                            source,
                        ]
                    )
                    self.assertEqual(v.source_fps(source), rate)
                    v.normalize(source, replay)
                    info = v.detect(replay, lambda *_: None)
                    # The replay keeps the source rate, so frame numbers still map to seconds.
                    self.assertEqual(info["fps"], rate)
                    self.assertAlmostEqual(info["duration"], 1, delta=0.05)
                    self.assertEqual(info["points"], [])
                    self.assertTrue(v.segment(info)[0]["fallback"])

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_import_quality(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / "source.mp4"
            replay = path / "video.mp4"
            v.ff(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "color=black:size=1920x1080:rate=30:duration=1",
                    "-c:v",
                    "libx264",
                    source,
                ]
            )
            for quality, size in (("compact", [1280, 720]), ("original", [1920, 1080])):
                with self.subTest(quality=quality):
                    v.normalize(source, replay, quality=quality)
                    info = v.detect(replay, lambda *_: None)
                    self.assertEqual(info["size"], size)
                    # Analysis always works on the 1280-wide view, whatever the replay size.
                    self.assertEqual(info["height"], 720)
            with self.assertRaises(ValueError):
                v.normalize(source, replay, quality="ultra")

    def test_rate_conversion(self):
        self.assertEqual((v.nframes(3, 30), v.nframes(3, 60), v.nframes(3, 24)), (3, 6, 2))
        self.assertEqual((v.pace(215, 30), v.pace(215, 60)), (215, 107.5))
        self.assertTrue(v.usable(59.94))
        self.assertFalse(v.usable(0) or v.usable(float("nan")) or v.usable(1000))


if __name__ == "__main__":
    unittest.main()
