"""InpaintNet rectification logic: mask generation and gap filling (no weights)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.core import vision as v
from shuttle.engines import tracknet


class InpaintMaskTests(unittest.TestCase):
    def test_interior_gap_masked(self):
        vis = [1, 1, 1, 0, 0, 1, 1]
        y = [200, 205, 210, 0, 0, 230, 235]
        mask = tracknet._inpaint_mask(v.np.array(y), v.np.array(vis), th_h=36)
        self.assertEqual(mask.tolist(), [0, 0, 0, 1, 1, 0, 0])

    def test_leading_gap_masked(self):
        vis = [0, 0, 1, 1]
        y = [0, 0, 200, 205]
        mask = tracknet._inpaint_mask(v.np.array(y), v.np.array(vis), th_h=36)
        self.assertEqual(mask.tolist(), [1, 1, 0, 0])

    def test_out_of_frame_not_masked(self):
        # Ball disappears and never reappears in-frame: leave it alone.
        vis = [1, 1, 0, 0, 0]
        y = [200, 205, 0, 0, 0]
        mask = tracknet._inpaint_mask(v.np.array(y), v.np.array(vis), th_h=36)
        self.assertEqual(mask.tolist(), [0, 0, 0, 0, 0])

    def test_low_reappear_not_masked(self):
        # Reappears near the top edge (y <= th_h): not a recoverable occlusion.
        vis = [1, 1, 0, 1, 1]
        y = [200, 205, 0, 10, 12]
        mask = tracknet._inpaint_mask(v.np.array(y), v.np.array(vis), th_h=36)
        self.assertEqual(mask.tolist(), [0, 0, 0, 0, 0])

    def test_max_gap_caps_dropout(self):
        # A 20-frame disappearance is too long to bridge, even if it reappears
        # in-frame; a short one still fills.
        vis = [1, 1] + [0] * 20 + [1, 1]
        y = [200, 205] + [0] * 20 + [230, 235]
        mask = tracknet._inpaint_mask(v.np.array(y), v.np.array(vis), th_h=36, max_gap=12)
        self.assertEqual(int(mask.sum()), 0)
        vis = [1, 1, 0, 0, 1, 1]
        y = [200, 205, 0, 0, 230, 235]
        mask = tracknet._inpaint_mask(v.np.array(y), v.np.array(vis), th_h=36, max_gap=12)
        self.assertEqual(mask.tolist(), [0, 0, 1, 1, 0, 0])


class RectifyTests(unittest.TestCase):
    def _raw(self):
        return [
            [[0.9, 100, 200]],
            [[0.9, 110, 205]],
            [[0.9, 120, 210]],
            [],
            [],
            [[0.9, 150, 230]],
            [[0.9, 160, 235]],
        ]

    def test_fills_gap(self):
        def fake(seq):
            out = v.np.zeros((1, 2, seq.shape[2]), v.np.float32)
            out[0, 0, :] = 0.5
            out[0, 1, :] = 0.3
            return out

        with mock.patch.object(tracknet, "inpaint_net", return_value=fake):
            raw, filled = tracknet.rectify(self._raw(), 720, 30, [])
        self.assertEqual(filled, 2)
        # Synthetic peaks are prepended at the invisible frames 3 and 4.
        self.assertEqual(raw[3][0][0], tracknet.INPAINT_SCORE)
        self.assertEqual(raw[4][0][0], tracknet.INPAINT_SCORE)
        self.assertAlmostEqual(raw[3][0][1], 640.0)
        self.assertAlmostEqual(raw[3][0][2], 216.0)

    def test_does_not_bridge_cut(self):
        def fake(seq):
            out = v.np.zeros((1, 2, seq.shape[2]), v.np.float32)
            out[0, 0, :] = 0.5
            out[0, 1, :] = 0.3
            return out

        with mock.patch.object(tracknet, "inpaint_net", return_value=fake):
            raw, filled = tracknet.rectify(self._raw(), 720, 30, [4])
        # A cut at frame 4 separates the frames; the dropout cannot be bridged.
        self.assertEqual(filled, 0)

    def test_no_model_returns_unchanged(self):
        raw = self._raw()
        with mock.patch.object(tracknet, "inpaint_net", return_value=None):
            result, filled = tracknet.rectify(raw, 720, 30, [])
        self.assertEqual(filled, 0)
        self.assertIs(result, raw)


if __name__ == "__main__":
    unittest.main()
