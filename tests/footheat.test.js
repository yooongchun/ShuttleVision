'use strict';
// Run with node --test tests/footheat.test.js (no browser or model required).
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const code = readFileSync(require.resolve('../web/js/footheat.js'), 'utf8');
const players = readFileSync(require.resolve('../web/js/players.js'), 'utf8');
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

test('movement heat blocks aggregate the same footprint into 0.25 m cells', () => {
  const at = replay(30, [{ start: 0, end: 1 }], [stationary(30)]);
  const { blocks, blockPeak, counts, peak } = at(29);
  // Center (90, 170) lies in block column 18, row 34.
  const block = 34 * 36 + 18;
  const blockSum = blocks.reduce((sum, value) => sum + value, 0);
  const gridSum = counts.reduce((sum, value) => sum + value, 0);
  assert.equal(blockSum, gridSum);
  assert.ok(blocks[block] > 0);
  assert.ok(blockPeak > 0);
  // The heat-map peak is the hottest 25 cm block, not the fine-grid peak.
  assert.equal(blockPeak, Math.max(...blocks));
  assert.ok(blockPeak > peak);
  // Selecting a partner gives an empty heat map for that player.
  const partner = at(29, null, '2');
  assert.equal(partner.blockPeak, 0);
  assert.equal([...partner.blocks].every((value) => value === 0), true);
});

test('movement heat map follows the floor and can render beside the retained lines', () => {
  const at = replay(10, [{ start: 0, end: 1 }], [stationary(10)]);
  const state = at(9);
  const data = { floor: [[2, 0, 5], [0, 3, 8], [0, 0, 1]] };
  const context = {
    data,
    footHeatColor: (t) => `rgb(${Math.round(t * 255)},0,0)`,
    $: () => ({ hidden: false, textContent: '' }),
    projectFoot: (x, y) => [x * 10 + 100, y * 10 + 100],
    teamColor: () => '#fff',
    Path2D,
  };
  vm.runInNewContext(code, context);
  const fills = [];
  const canvas = {
    save() {},
    restore() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    closePath() {},
    fill() {
      fills.push({ style: this.fillStyle, alpha: this.globalAlpha });
    },
    set globalAlpha(value) {
      this._alpha = value;
    },
    get globalAlpha() {
      return this._alpha;
    },
    set fillStyle(value) {
      this._style = value;
    },
    get fillStyle() {
      return this._style;
    },
  };
  context.drawFootHeatMap(canvas, state);
  assert.ok(fills.length > 0);
  assert.ok(fills.every((f) => f.alpha === 0.5));
  assert.ok(fills.every((f) => /^rgb\(\d+,\d+,\d+\)$/.test(f.style)));
  assert.ok(fills.some((f) => f.style !== 'rgb(0,0,0)'));
  // The retained-line painter must stay independent and use the same state.
  const strokes = [];
  const strokeCanvas = {
    save() {},
    restore() {},
    set globalAlpha(value) {
      this._alpha = value;
    },
    get globalAlpha() {
      return this._alpha;
    },
    set strokeStyle(value) {
      this._style = value;
    },
    get strokeStyle() {
      return this._style;
    },
    stroke(line) {
      strokes.push({ style: this._style, alpha: this._alpha, line });
    },
  };
  strokes.length = 0;
  context.drawFootLines(strokeCanvas, state);
  assert.equal(strokes.length, 1);
  assert.equal(strokes[0].alpha, 0.52);
});

test('movement heat toggle is independent from the retained move path toggle and syncs the 3D button', () => {
  const elements = {};
  const on = new Set();
  const context = {
    dirty: false,
    fps: () => 30,
    step: () => 4,
    video: { paused: true },
    overlay: { addEventListener() {} },
    $: (id) => {
      if (!elements[id]) {
        elements[id] = {
          attrs: {},
          onclick: null,
          onchange: null,
          hidden: false,
          classList: {
            contains: () => on.has(id),
            toggle: (name) => {
              assert.equal(name, 'on');
              if (on.has(id)) {
                on.delete(id);
                return false;
              }
              on.add(id);
              return true;
            },
          },
          setAttribute(name, value) {
            this.attrs[name] = String(value);
          },
        };
      }
      return elements[id];
    },
  };
  vm.runInNewContext(code, context);
  context.initFootHeat();
  elements.movementHeat.onclick();
  assert.equal(on.has('movementHeat'), true);
  assert.equal(on.has('courtHeat'), true);
  assert.equal(on.has('heatToggle'), false);
  assert.equal(elements.movementHeat.attrs['aria-pressed'], 'true');
  assert.equal(elements.courtHeat.attrs['aria-pressed'], 'true');
  elements.heatToggle.onclick();
  assert.deepEqual([...on].sort(), ['courtHeat', 'heatToggle', 'movementHeat']);
  assert.equal(context.dirty, true);
  // The 3D button controls the same movement-heat switch and keeps both buttons in sync.
  elements.courtHeat.onclick();
  assert.equal(on.has('courtHeat'), false);
  assert.equal(on.has('movementHeat'), false);
  assert.equal(elements.courtHeat.attrs['aria-pressed'], 'false');
  assert.equal(elements.movementHeat.attrs['aria-pressed'], 'false');
  assert.equal(on.has('heatToggle'), true);
});

test('3D movement heat paints the same blocks on the court floor', () => {
  const at = replay(10, [{ start: 0, end: 1 }], [stationary(10)]);
  const state = at(9);
  const data = { floor: [[2, 0, 5], [0, 3, 8], [0, 0, 1]] };
  const context = { data, $: () => ({ hidden: false, textContent: '' }), Path2D };
  vm.runInNewContext(code, context);
  const fills = [];
  const canvas = {
    save() {},
    restore() {},
    clip() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    closePath() {},
    fill() {
      fills.push({ style: this.fillStyle, alpha: this.globalAlpha });
    },
    set globalAlpha(value) {
      this._alpha = value;
    },
    get globalAlpha() {
      return this._alpha;
    },
    set fillStyle(value) {
      this._style = value;
    },
    get fillStyle() {
      return this._style;
    },
  };
  const p = ([x, y, z = 0]) => [400 + x * 20, 300 - y * 20 - z * 5];
  context.drawFootHeatMap3D(canvas, state, p);
  assert.ok(fills.length > 0);
  assert.ok(fills.every((f) => f.alpha === 0.5));
  assert.ok(fills.every((f) => /^rgb\(\d+,\d+,\d+\)$/.test(f.style)));
  // Blocks outside the court bounds are clipped/skipped; only cells near the player remain.
  assert.ok(fills.length < 62);
});
