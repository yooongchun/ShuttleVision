"""Smoke tests using generated inputs; no private recordings or model weights."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.core import vision as v
from shuttle.engines import tracknet, players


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

    def test_multi_candidate_tracks_neighbour_peak(self):
        raw = []
        for f in range(40):
            x, y = 150 + 6 * f, 220 + 0.05 * (f - 20) ** 2
            main = [0.48, x, y]
            # A stronger fixed peak on an adjacent court for part of the flight.
            other = [0.78, 920 + 2 * f, 260]
            raw.append([main] if not 12 <= f <= 18 else [[0.78, *other[1:]], main])
        tracks = tracknet.new_tracks(raw, [], 30)
        self.assertEqual(sorted(tracks), list(range(40)))
        for f in range(12, 19):
            self.assertAlmostEqual(tracks[f][1], 150 + 6 * f, delta=0.1)

    def test_multi_candidate_keeps_low_score_candidate_through_gap(self):
        raw = []
        for f in range(22):
            x = 100 + 9 * f
            if f == 10:
                raw.append([[0.65, 700, 100], [0.34, x, 250]])
            else:
                raw.append([[0.62, x, 250], [0.3, 800, 100]])
        tracks = tracknet.new_tracks(raw, [], 30)
        self.assertIn(10, tracks)
        self.assertAlmostEqual(tracks[10][1], 190.0, delta=0.1)

    def test_static_low_confidence_artifacts_are_filtered(self):
        raw = [[[0.45, 500 + 0.08 * f, 300 + 0.06 * f]] for f in range(80)]
        self.assertEqual(tracknet.new_tracks(raw, [], 30), {})

    def test_multi_candidate_follows_main_ball_at_impact(self):
        raw = []
        for f in range(30):
            if f < 15:
                x, y = 200 + 10 * f, 100 + 8 * f
            else:
                x, y = 350 - 10 * (f - 15), 220 + 8 * (f - 15)
            raw.append([[0.6, x, y]])
        tracks = tracknet.new_tracks(raw, [], 30)
        self.assertEqual(len(tracks), 30)
        self.assertEqual((tracks[14][1], tracks[14][2]), (340.0, 212.0))
        self.assertEqual((tracks[15][1], tracks[15][2]), (350.0, 220.0))

    def test_multi_candidate_does_not_bridge_long_absence(self):
        raw = [[[0.7, 300 + 4 * f, 200]] if f < 10 or f >= 30 else [] for f in range(40)]
        tracks = tracknet.new_tracks(raw, [], 30)
        self.assertEqual(sorted(tracks), list(range(10)) + list(range(30, 40)))
        self.assertNotIn(15, tracks)
        self.assertNotEqual(tracks[9][3], tracks[30][3])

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

    @unittest.skipUnless(v.FF, "FFmpeg not installed")
    def test_audio_denoise_reduces_stationary_noise(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            source = path / "source.mp4"
            plain = path / "plain.mp4"
            clean = path / "clean.mp4"
            v.ff(
                [
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=160x90:rate=30:duration=2",
                    "-f",
                    "lavfi",
                    "-i",
                    "anoisesrc=color=pink:amplitude=0.1:duration=2",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    source,
                ]
            )
            self.assertIn("afwtdn", v.AUDIO_DENOISE_FILTER)
            self.assertTrue(v.audio_filter(True))
            self.assertEqual(v.audio_filter(False), "")
            v.normalize(source, plain, quality="proxy", fps=30)
            v.normalize(source, clean, quality="proxy", fps=30, denoise=True)

            def rms(file):
                out = subprocess.check_output(
                    [
                        v.FF,
                        "-nostdin",
                        "-v",
                        "error",
                        "-i",
                        str(file),
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        "16000",
                        "-f",
                        "s16le",
                        "-",
                    ]
                )
                samples = v.np.frombuffer(out, dtype="<i2").astype(v.np.float32) / 32768
                return float(v.np.sqrt(v.np.mean(samples * samples) + 1e-12))

            self.assertLess(rms(clean), rms(plain) * 0.55)

    def test_rate_conversion(self):
        self.assertEqual((v.nframes(3, 30), v.nframes(3, 60), v.nframes(3, 24)), (3, 6, 2))
        self.assertEqual((v.pace(215, 30), v.pace(215, 60)), (215, 107.5))
        self.assertTrue(v.usable(59.94))
        self.assertFalse(v.usable(0) or v.usable(float("nan")) or v.usable(1000))


if __name__ == "__main__":
    unittest.main()
