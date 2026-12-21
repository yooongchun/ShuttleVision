'use strict';
// Run with node --test tests/footheat.test.js (no browser or model required).
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const code = readFileSync(require.resolve('../web/footheat.js'), 'utf8');
const players = readFileSync(require.resolve('../web/players.js'), 'utf8');
const center = 170 * 180 + 90;

class Path2D {
  commands = [];
  moveTo(x, y) {
    this.commands.push(['M', x, y]);
  }
  lineTo(x, y) {
    this.commands.push(['L', x, y]);
  }
}

function replay(rate, rallies, sampleTracks) {
  const data = { floor: [[2, 0, 5], [0, 3, 8], [0, 0, 1]] };
  const context = { fps: () => rate, rows: () => rallies, sampleTracks, data, Path2D };
  vm.runInNewContext(`${players}\n${code}\ntracks = sampleTracks;`, context);
  let state;
  return (frame, scope = null, player = '0') => {
    const rally = scope ?? rallies.findLast((r) => frame >= r.start * rate) ?? rallies[0];
    state = context.updateFootHeat(state, frame, rally, player);
    return state;
  };
}

function stationary(n, x = 0) {
  return new Map(Array.from({ length: n }, (_, i) => [i, [i, x, 0]]));
}

test('seeks, repeated frames, landing, gaps and per-rally resets', () => {
  const rallies = [
    { start: 0.1, end: 0.6, land: [3] },
    { start: 0.8, end: 1.2 },
  ];
  const track = stationary(15);
  track.delete(9);
  const at = replay(10, rallies, [track]);
  assert.equal(at(0).peak, 0);
  assert.equal(at(2).peak, 2);
  assert.equal(at(2).peak, 2);
  assert.equal(at(7).peak, 3);
  assert.equal(at(14).peak, 3);
  assert.equal(at(2).peak, 2);
  assert.equal(at(14).peak, 3);
  assert.equal(at(10, rallies[1]).peak, 2);
  assert.equal(at(2, rallies[0]).peak, 2);
});

test('retained lines follow exact projected positions and never bridge gaps or rallies', () => {
  const rallies = [{ start: 0, end: 0.5 }, { start: 0.5, end: 1, land: [6] }];
  const track = stationary(10);
  track.set(1, [1, 0.125, 0.5]);
  track.delete(2);
  const at = replay(10, rallies, [track, stationary(10, 1)]);
  const commands = at(0).paths[0].line.commands;
  at(1);
  at(1);
  assert.deepEqual(commands, [['M', 5, 8], ['L', 5.25, 9.5]]);
  at(4);
  assert.deepEqual(commands.map(([op]) => op), ['M', 'L', 'M', 'L']);
  assert.deepEqual(at(9).paths[0].line.commands, [['M', 5, 8], ['L', 5, 8]]);
  assert.equal(at(1).paths[0].line.commands.length, 2);
  const all = at(9, rallies[1], 'all').paths;
  assert.equal(all.length, 2);
  assert.deepEqual(all[0].line.commands, [['M', 5, 8], ['L', 5, 8]]);
  assert.deepEqual(all[1].line.commands, [['M', 7, 8], ['L', 7, 8]]);
});

test('selecting a partner or all players replaces the old footprints', () => {
  const at = replay(30, [{ start: 0, end: 1 }], [stationary(30), new Map(), stationary(15, 1)]);
  assert.equal(at(29).counts[center], 30);
  const partner = at(29, null, '2');
  assert.equal(partner.counts[center], 0);
  assert.equal(partner.counts[center + 20], 15);
  const all = at(29, null, 'all');
  assert.equal(all.counts[center], 30);
  assert.equal(all.counts[center + 20], 15);
});

test('equal dwell times at different frame rates and a 35 cm radius', () => {
  for (const rate of [24, 30, 60]) {
    const at = replay(rate, [{ start: 0, end: 1 }], [stationary(rate)]);
    const { counts } = at(rate);
    assert.equal(counts[center + 7] / rate, 1);
    assert.equal(counts[center + 8], 0);
  }
});
