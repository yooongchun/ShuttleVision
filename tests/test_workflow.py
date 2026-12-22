import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shuttle.core import workflow, vision


def example():
    intervals = [(0, 9.9), (12, 22), (23, 38), (40, 60), (62, 92)]
    return dict(duration=92, fps=30, doubles=False, rallies=[
        dict(start=a, end=b, land=None, winner='', verified=False) for a, b in intervals
    ])


class ProjectWorkflow(unittest.TestCase):
    def test_boundaries_are_not_preview_handles(self):
        info = dict(points=[[f, 200, 70, 1] for f in range(30, 331)], audio=[],
                    fps=30, cuts=[], duration=12, height=720)
        info['rallies'] = vision.segment(info)
        workflow.prepare(info, new=True)
        r = info['rallies'][0]
        self.assertEqual((r['start'], r['end'], r['selected']), (1, 11, False))
        self.assertEqual(list(workflow.clips(info, [r])), [(0, 12)])

    def test_threshold_and_handles(self):
        info = workflow.prepare(example(), new=True)
        self.assertEqual(info['workflow']['step'], 2)
        self.assertFalse(info['workflow']['scoring'])
        self.assertEqual([r['selected'] for r in info['rallies']], [False, False, True, True, True])
        self.assertEqual(list(workflow.clips(info, workflow.chosen(info))),
                         [(22, 39), (39, 61), (61, 92)])

    def test_fifteen_second_cutoff_is_only_applied_at_import(self):
        info = example()
        info['duration'] = 175
        for i, duration in enumerate([14.999, 15, 15.001, 29.999, 30]):
            info['rallies'][i].update(start=i * 35, end=i * 35 + duration)
        workflow.prepare(info, new=True)
        self.assertEqual([r['selected'] for r in info['rallies']], [False, True, True, True, True])
        info['rallies'][0]['selected'] = True
        info['rallies'][-1]['selected'] = False
        workflow.prepare(info)
        self.assertTrue(info['rallies'][0]['selected'])
        self.assertFalse(info['rallies'][-1]['selected'])

    def test_selection_requires_confirmation_and_never_loses_hidden_rows(self):
        info = workflow.prepare(example(), new=True)
        with self.assertRaises(ValueError):
            workflow.configure(info, dict(step=3))
        patch = dict(rallies=deepcopy(info['rallies']), revision=0)
        patch['rallies'][2]['selected'] = False
        workflow.select(info, patch)
        with self.assertRaises(ValueError):
            workflow.select(info, patch)
        workflow.configure(info, dict(step=3, confirm=True, revision=1))
        self.assertEqual([r['uid'] for r in workflow.active(info)['rallies']], ['r4', 'r5'])
        self.assertEqual(len(info['rallies']), 5)
        with self.assertRaises(ValueError):
            workflow.configure(info, dict(step=5, scoring=True))
        workflow.select(info, dict(revision=1, rallies=[dict(r, selected=False) for r in info['rallies']]))
        self.assertFalse(info['workflow']['confirmed'])
        with self.assertRaises(ValueError):
            workflow.configure(info, dict(confirm=True, revision=2, step=4))

    def test_legacy_projects_preserve_short_scored_clips(self):
        info = example()
        info['rallies'][0]['winner'] = 'B'
        workflow.prepare(info, has_pose=True)
        self.assertEqual(info['workflow']['step'], 5)
        self.assertTrue(info['workflow']['scoring'])
        self.assertEqual(len(workflow.chosen(info)), 5)
        self.assertEqual(next(workflow.clips(info, info['rallies'])), (0, 9.9))
        self.assertEqual(info['rallies'][0]['winner'], 'B')
        self.assertEqual(workflow.prepare(info, new=True), info)

    def test_saved_step_changes_do_not_lose_confirmation(self):
        info = workflow.prepare(example(), new=True)
        workflow.configure(info, dict(step=3, confirm=True, revision=0))
        for step in [4, 5, 2, 3]:
            workflow.configure(info, dict(step=step))
            self.assertEqual(info['workflow']['step'], step)
        self.assertFalse(info['workflow']['scoring'])
        rows = [dict(r, selected=True) for r in info['rallies']]
        workflow.select(info, dict(revision=0, rallies=rows))
        workflow.configure(info, dict(step=5, confirm=True, revision=1, scoring=True))
        self.assertTrue(info['workflow']['scoring'])
        workflow.select(info, dict(revision=1, rallies=[dict(r, selected=False) for r in rows]))
        self.assertFalse(info['workflow']['scoring'])

    def test_duplicate_ids_and_overlapping_intervals_rejected(self):
        info = workflow.prepare(example())
        for invalid in [dict(uid='r1'), dict(uid='../r1'), dict(start=5), dict(end=94)]:
            rows = deepcopy(info['rallies'])
            rows[1].update(invalid)
            with self.assertRaises(ValueError):
                workflow.validate_rows(info, rows)

    def test_partial_pose_update_preserves_uncached_legacy_rallies(self):
        info = workflow.prepare(example(), has_pose=True)
        old = dict(tracks=[[[30, 1], [400, 2]], []], events=[[30, 0], [400, 0]])
        new = dict(selected=['r2'], tracks=[[[400, 7]], []], events=[])
        result = workflow.merge_pose(info, old, new)
        self.assertEqual(result['tracks'][0], [[30, 1], [400, 7]])
        self.assertEqual(result['events'], [[30, 0]])

    def test_identity_applies_to_tracks_and_events_without_mutating_model_data(self):
        info = workflow.prepare(example())
        pose = dict(tracks=[[[1, 1], [400, 2], [800, 3]], [[400, 4]]], events=[[400, 1, 9]])
        workflow.configure(info, dict(uid='r2', order=[1, 0], names=['甲', '乙', '', ''], focus=0))
        output = workflow.identify(info, pose)
        self.assertEqual(output['tracks'][0], [[1, 1], [400, 4], [800, 3]])
        self.assertEqual(output['events'], [[400, 0, 9]])
        self.assertEqual(pose['events'][0][1], 1)
        with self.assertRaises(ValueError):
            workflow.configure(info, dict(uid='r1', order=[0, 0]))
        workflow.configure(info, dict(uid='r2', order=[1, 0], following=True))
        self.assertEqual(workflow.identify(info, pose)['tracks'][1][-1], [800, 3])
