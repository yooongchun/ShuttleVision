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
        return [dict(t=round(i * step, 3), label=label, probs=[0, 0, 0]) for i, label in enumerate(labels)]

    def test_upstream_window_merge_requires_six_actions_in_two_seconds(self):
        frames = self.frames(
            [0, 1, 0, 1, 0, 0, 1, 1, 1, 1, 0, 1, 1, 0, 0, 1, 0, 1, 1, 0, 0, 1, 1, 1]
        )
        spans = huji_engine.windows(frames)
        self.assertEqual(spans[0][0], 0.167)
        self.assertLess(spans[0][1], 4.05)
        self.assertEqual(len(spans), 1)

    def test_sparse_actions_do_not_form_a_rally(self):
        frames = self.frames([1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1])
        self.assertEqual(huji_engine.windows(frames), [])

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
