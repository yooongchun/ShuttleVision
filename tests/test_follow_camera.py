import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.engines import annotated, follow_camera as camera


def player(frame, x, y=420):
    joints = [[x, y, 0.9] for _ in range(17)]
    joints[0][1] -= 130
    joints[15][1] += 180
    return [frame, 0, -1, 0, joints]


class FollowCamera(unittest.TestCase):
    def setUp(self):
        self.info = dict(fps=30, duration=4, height=720, corners=[[10, 10]],
                         rallies=[dict(start=0, end=4)], workflow=dict(padding=0))
        self.pose = dict(corners=self.info['corners'], tracks=[[], []])

    def windows(self, track, view='portrait'):
        self.pose['tracks'][0] = track
        return np.array(camera.plan(self.info, self.pose, view)[0]['windows'])

    def test_dead_zone_jump_and_isolated_bad_detection(self):
        track = [player(i, 500 + i % 10, 420 - i % 25) for i in range(120)]
        track[32] = player(32, 1200)
        windows = self.windows(track)
        np.testing.assert_allclose(windows, np.tile([297.5, 0, 405, 720], (120, 1)))
        self.assertTrue((np.ptp(self.windows(track, 'wide'), axis=0) == 0).all())

    def test_leading_and_mid_rally_cuts_never_blend(self):
        self.info['cuts'] = [0, 1, 58, 59]
        windows = self.windows([player(i, 120 if i < 60 else 1200) for i in range(120)])
        self.assertTrue((windows[:60, 0] == 0).all())
        self.assertTrue((windows[60:, 0] == 875).all())

    def test_padding_short_gap_and_long_loss(self):
        self.info['rallies'] = [dict(start=0.2, end=1.5), dict(start=2, end=3.9)]
        self.info['workflow']['padding'] = 0.5
        self.pose['tracks'][0] = [player(i, 400) for i in [7, 9, 20, 39]] + [player(61, 960)]
        one, two = camera.plan(self.info, self.pose, 'portrait')
        self.assertEqual([one['first'], two['first']], [0, 52])
        self.assertEqual([len(one['windows']), len(two['windows'])], [52, 68])
        self.assertEqual(one['windows'][8][0], 197.5)
        self.assertEqual(two['windows'][9][0], 757.5)
        self.info['rallies'] = [dict(start=0, end=4)]
        lost = self.windows([player(2, 300), player(117, 980)])
        self.assertAlmostEqual(lost[60, 0] + 202.5, 640, delta=25)

    def test_horizontal_pan_and_vertical_clearance(self):
        track = [player(i, 320 + i * 5, 320 + i) for i in range(120)]
        track[0][4][10][1] = 125
        windows = self.windows(track, 'wide')
        self.assertLess(windows[0, 0], windows[-1, 0])
        self.assertLess(np.abs(np.diff(windows[:, 0])).max(), 6)
        self.assertTrue((np.ptp(windows[:, 1:], axis=0) == 0).all())
        for x, y, w, h in windows:
            self.assertLessEqual(y, 125)
            self.assertGreaterEqual(y + h, 619)
            self.assertLessEqual(x + w, 1280.001)
            self.assertAlmostEqual(w / h, 16 / 9, places=5)

    def test_missing_or_stale_pose_and_doubles(self):
        for info, pose in [(self.info, None), (self.info, self.pose),
                           (self.info, dict(self.pose, camera=[[0, 1]])),
                           (dict(self.info, doubles=True), self.pose)]:
            with self.assertRaises(ValueError):
                camera.plan(info, pose, 'wide')
        with self.assertRaises(ValueError):
            self.windows([player(0, 100)], 'invalid')

    def test_master_scale_and_even_output(self):
        self.assertEqual(camera.output_size((1920, 1080), 'portrait'), (608, 1080))
        self.assertEqual(camera.output_size((1280, 720), 'portrait'), (406, 720))
        self.assertEqual(camera.output_size((3840, 2160), 'wide'), (3840, 2160))
        master = np.zeros((360, 640, 3), np.uint8)
        master[90:270, 160:480] = 255
        cropped = annotated._crop(master, [320, 180, 640, 360], 720, (320, 180))
        self.assertEqual(cropped.min(), 255)
