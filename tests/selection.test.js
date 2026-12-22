'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { readFileSync } = require('node:fs');
const editor = { window: {} };
vm.runInNewContext(readFileSync(require.resolve('../web/js/selection.js'), 'utf8'), editor);

function rally(uid, start, end, selected = false) {
  return { uid, start, end, selected, verified: false, land: null };
}
function edit(rows, mode, value) {
  const r = rows.find((row) => row.uid === 'target');
  const limits = editor.editLimits(rows, r, 60);
  const range = editor.proposedRange(r, mode, value, limits);
  const result = editor.adjustRallies(rows, r, range, 30, () => 'fragment');
  assert.equal(result.error, undefined);
  const after = Array.from(result.rows ?? rows);
  after.forEach((row, i) => {
    assert.ok(row.start >= (after[i - 1]?.end ?? 0));
    assert.ok(row.end <= 60 && row.end - row.start >= 0.099999);
  });
  return { ...result, after, hit: range.hit, spans: after.map((r) => [r.start, r.end]) };
}

test('extend through hidden neighbours and stop at a checked rally without mutating the undo snapshot', () => {
  const rows = [rally('protected', 0, 2, true), rally('short', 3, 6), rally('gap', 7, 8),
    rally('target', 8, 30, true), rally('next', 31, 35), rally('protected2', 36, 55, true)];
  const before = structuredClone(rows);
  const earlier = edit(rows, 'start', 0);
  assert.match(earlier.hit, /已选回合/);
  assert.equal(earlier.affected, 2);
  assert.deepEqual(earlier.spans, [[0, 2], [2, 30], [31, 35], [36, 55]]);
  const later = edit(rows, 'end', 59);
  assert.match(later.hit, /已选回合/);
  assert.deepEqual(later.spans, [[0, 2], [3, 6], [7, 8], [8, 36], [36, 55]]);
  assert.deepEqual(rows, before);
});

test('partial trim invalidates only landings outside the remaining fragment', () => {
  const earlier = { ...rally('a', 2.5, 6), verified: true, land: [150, 100, 100] };
  const rows = [earlier, rally('target', 6, 20, true), rally('b', 21, 24)];
  assert.equal(edit(rows, 'start', 5.5).after[0].verified, true);
  const trimmed = edit(rows, 'start', 4);
  assert.deepEqual(trimmed.spans, [[2.5, 4], [4, 20], [21, 24]]);
  assert.equal(trimmed.after[0].land, null);
  assert.equal(trimmed.after[0].verified, false);
  assert.deepEqual(edit(rows, 'end', 23.95).spans, [[2.5, 6], [6, 23.95]]);
  assert.deepEqual(edit(rows, 'start', 0).spans, [[0, 20], [21, 24]]);
  assert.match(edit(rows, 'end', 60).hit, /视频结尾/);
});

test('sliding across unchecked rallies only cuts the destination, preserving both sides and ordering', () => {
  const rows = [rally('a', 1, 20), rally('crossed', 21, 25), rally('target', 28, 33, true)];
  const moved = edit(rows, 'move', -23);
  assert.deepEqual(moved.spans, [[1, 5], [5, 10], [10, 20], [21, 25]]);
  assert.equal(new Set(moved.after.map((r) => r.uid)).size, 4);
  assert.equal(moved.after[1].uid, 'target');
  assert.equal(moved.after[1].selected, true);
  assert.equal(moved.after[3], rows[1]);
  assert.equal(edit(rows, 'move', 0).rows, undefined);
});

test('move preserves duration and never crosses checked neighbours, even when the target is unchecked', () => {
  const rows = [rally('a', 0, 8, true), rally('target', 11, 16), rally('b', 20, 40, true)];
  assert.deepEqual(edit(rows, 'move', -30).spans[1], [8, 13]);
  assert.deepEqual(edit(rows, 'move', 50).spans[1], [15, 20]);
});
