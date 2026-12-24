"""Hermetic tests for the Huji play-state classifier and NCNN fallback."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.engines import huji_engine
from shuttle.core import vision as v


class HujiTests(unittest.TestCase):
    def frames(self, labels, step=0.167):
        return [
            dict(t=round(i * step, 3), label=label, probs=[0, 1.0 if label == 1 else 0.0, 0])
            for i, label in enumerate(labels)
        ]

    def test_noisy_flicker_merges_into_one_rally(self):
        # Alternating probabilities around 0.5 with short dips should stay one span.
        labels = [1 if i % 3 else 0 for i in range(60)]
        spans = huji_engine.windows(self.frames(labels))
        self.assertEqual(len(spans), 1)
        self.assertLessEqual(spans[0][0], 0.167)

    def test_short_dip_does_not_split_a_rally(self):
        labels = [1] * 30 + [0] * 3 + [1] * 30
        self.assertEqual(len(huji_engine.windows(self.frames(labels))), 1)

    def test_sparse_actions_do_not_form_a_rally(self):
        frames = self.frames([1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1])
        self.assertEqual(huji_engine.windows(frames), [])

    def test_boundary_keeps_play_at_start_and_end(self):
        frames = self.frames([1] * 6)
        self.assertEqual(huji_engine.windows(frames), [[0.0, 0.835]])
        # A single isolated sample at the edge must not be amplified into a rally.
        self.assertEqual(huji_engine.windows(self.frames([1] + [0] * 60)), [])
        self.assertEqual(huji_engine.windows(self.frames([0] * 60 + [1])), [])

    def test_play_window_clamps_to_video_duration_and_filters_short(self):
        frames = [dict(t=round(i * 0.167, 3), label=1, probs=[0, 1, 0]) for i in range(6)]
        with patch.object(huji_engine, "infer", return_value={"samples": 6, "frames": frames}):
            rows, meta = huji_engine.detect_rallies("clip.mp4", {"duration": 0.1}, kind="singles")
        self.assertEqual(rows, [])
        self.assertEqual(meta["kind"], "singles")
        with patch.object(huji_engine, "infer", return_value={"samples": 6, "frames": frames}):
            rows, meta = huji_engine.detect_rallies("clip.mp4", {"duration": 0.9}, kind="singles")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["end"], 0.835)

    def test_static_poster_and_edge_person_are_not_counted(self):
        constant_poster = [0.5, [170.0, 380.0, 55.0, 154.0], [], [0, 0, 0]]
        edge = [0.6, [1225.0, 294.0, 55.0, 140.0], [], [0, 0, 0]]
        rows = []
        for i in range(9):
            mover = [0.9, [600.0 + i * 25, 340.0, 180.0, 380.0], [], [0, 0, 0]]
            det = [constant_poster, mover]
            if i in (1, 4, 7):
                det.append(edge)
            rows.append(det)
        self.assertEqual(huji_engine.active_counts(rows), [1] * 9)
        self.assertEqual(huji_engine.kind_vote(huji_engine.active_counts(rows))[0], "singles")

    def test_detect_kind_falls_back_to_doubles_only_with_real_players(self):
        # Two movers plus a static poster in every frame -> singles.
        poster = [0.5, [170.0, 380.0, 55.0, 154.0], [], [0, 0, 0]]
        rows = [
            [poster, [0.9, [100.0 + i * 20, 340.0, 180.0, 380.0], [], [0, 0, 0]],
             [0.9, [700.0 - i * 15, 420.0, 170.0, 360.0], [], [0, 0, 0]]]
            for i in range(9)
        ]
        self.assertEqual(huji_engine.kind_vote(huji_engine.active_counts(rows))[0], "singles")

    def test_unreliable_auto_kind_switches_and_falls_back(self):
        noisy = dict(
            samples=120,
            frames=[dict(t=round(i / 6, 3), label=i % 2,
                         probs=[0.5, 0.5, 0.0] if i % 2 else [0.45, 0.45, 0.1])
                    for i in range(120)],
        )
        good = dict(
            samples=120,
            frames=[dict(t=round(i / 6, 3), label=1 if i > 12 else 0,
                         probs=[0.05, 0.95, 0.0] if i > 12 else [0.9, 0.05, 0.05])
                    for i in range(120)],
        )
        with patch.object(huji_engine, "auto_kind", return_value="doubles"), \
             patch.object(huji_engine, "available", return_value=True):
            with patch.object(huji_engine, "infer", side_effect=lambda v, k, **kw: good if k == "singles" else noisy):
                rows, meta = huji_engine.detect_rallies("clip.mp4", {"duration": 20.0})
            self.assertEqual(meta["kind"], "singles")
            self.assertTrue(meta["reliable"])
            self.assertEqual(len(rows), 1)
            with patch.object(huji_engine, "infer", return_value=noisy):
                rows, meta = huji_engine.detect_rallies("clip.mp4", {"duration": 20.0})
            self.assertEqual(rows, [])
            self.assertIn("fallback_reason", meta)
            # An explicit discipline choice is never silently swapped.
            with patch.object(huji_engine, "infer", return_value=noisy):
                rows, meta = huji_engine.detect_rallies(
                    "clip.mp4", {"duration": 20.0}, kind="singles")
            self.assertEqual(meta["kind"], "singles")
            self.assertFalse(meta["reliable"])

    def test_available_and_verify_missing_files(self):
        with patch.object(v, "MODELS", Path("/does-not-exist")):
            self.assertFalse(huji_engine.available("singles"))
            self.assertFalse(huji_engine.available("doubles"))
            self.assertTrue(huji_engine.verify_models())

    def test_crop_preparation_rejects_empty_region(self):
        import numpy as np
        with self.assertRaises(ValueError):
            huji_engine._prepare(np.zeros((10, 10, 3), np.uint8), [0, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()
