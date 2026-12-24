'use strict';
// Run with node --test tests/avatar.test.js (no browser or model required).
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const code = readFileSync(require.resolve('../web/js/avatar.js'), 'utf8');

function joints(cx = 900, cy = 340, torso = 80, faceConf = 0.9) {
  const row = Array.from({ length: 5 }, () => [cx, cy, faceConf]);
  const shoulderY = cy + torso * 0.42;
  const hipY = shoulderY + torso;
  row.push([cx, shoulderY, 0.9], [cx, shoulderY, 0.9]);
  for (let i = 0; i < 4; i++) row.push([cx, shoulderY + torso * 0.3, 0.9]);
  row.push([cx, hipY, 0.9], [cx, hipY, 0.9]);
  for (let i = 0; i < 4; i++) row.push([cx, hipY + torso * 0.5, 0.9]);
  return row;
}

function sandbox() {
  return vm.runInNewContext(code + '\n({ avatarHeadAnchor, avatarPlan, avatarBoxesAt })', {
    pose: null,
    fps: () => 30,
    avatarOn: false,
    avatarScope: 'far',
  });
}

test('head anchor follows confident face keypoints and falls back to torso', () => {
  const c = sandbox();
  const box = c.avatarHeadAnchor(joints(900, 340, 80, 0.9));
  assert.ok(Math.abs(box[0] - 900) < 0.5);
  assert.ok(Math.abs(box[1] - 340) < 0.5);
  assert.ok(Math.abs(box[2] - 24) < 0.5);
  const back = c.avatarHeadAnchor(joints(900, 340, 80, 0.05));
  assert.ok(Math.abs(back[1] - 340) < 1);
  assert.equal(c.avatarHeadAnchor(joints(900, 340, 2)), null);
  assert.equal(c.avatarHeadAnchor(null), null);
});

test('plan filters far side, interpolates short gaps and splits long gaps', () => {
  const c = sandbox();
  const pose = {
    tracks: [
      Array.from({ length: 10 }, (_, f) => [f, 0, -4, 0, joints(500, 300, 80)]),
      Array.from({ length: 10 }, (_, f) => [f, 0, 4, 0, joints(900, 300, 40)]).filter((r) => r[0] !== 4 && r[0] !== 5),
    ],
  };
  const far = c.avatarPlan(pose, 'far', 30);
  const all = c.avatarPlan(pose, 'all', 30);
  assert.deepEqual([...far.keys()].sort((a, b) => a - b), [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
  assert.equal(far.get(4).length, 1);
  assert.equal(all.get(4).length, 2);
  const expected = far.get(3)[0][0] + (far.get(6)[0][0] - far.get(3)[0][0]) / 3;
  assert.ok(Math.abs(far.get(4)[0][0] - expected) < 1e-6);

  const longGap = { tracks: [[[0, 0, 4, 0, joints(900, 300, 40)], [60, 0, 4, 0, joints(900, 300, 40)]]] };
  const split = c.avatarPlan(longGap, 'far', 30);
  assert.deepEqual([...split.keys()].sort((a, b) => a - b), [0, 60]);
});

test('box lookup returns nothing while masking is off', () => {
  const context = {
    pose: { tracks: [[[0, 0, 4, 0, joints()]]] },
    fps: () => 30,
  };
  const c = vm.runInNewContext(
    code + '\n({ setOn: (v) => { avatarOn = v; }, avatarBoxesAt })',
    context,
  );
  assert.equal(c.avatarBoxesAt(0), null);
  c.setOn(true);
  assert.equal(c.avatarBoxesAt(0).length, 1);
});
