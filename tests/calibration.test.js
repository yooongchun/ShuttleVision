'use strict';
// Run with node --test tests/calibration.test.js (no browser or model required).
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');

const code = readFileSync(require.resolve('../web/js/app.js'), 'utf8');
const start = code.indexOf('function extendService(');
assert.ok(start >= 0, 'extendService not found in web/js/app.js');
let depth = 0,
  end = start;
for (let i = code.indexOf('{', start); i < code.length; i++) {
  if (code[i] === '{') depth++;
  else if (code[i] === '}' && --depth === 0) {
    end = i + 1;
    break;
  }
}
const context = {};
vm.runInNewContext(`${code.slice(start, end)}\nthis.extendService = extendService;`, context);
const extendService = context.extendService;

test('valid service-line corners extrapolate to outer corners', () => {
  const corners = extendService([
    [430, 360],
    [850, 360],
    [1000, 600],
    [280, 600],
  ]);
  assert.equal(corners.length, 4);
  for (const [x, y] of corners) {
    assert.ok(Number.isFinite(x) && Number.isFinite(y));
    assert.ok(Math.abs(x) < 5000 && Math.abs(y) < 5000);
  }
  // Far baseline sits above the far service line, near baseline below the near one.
  assert.ok(corners[0][1] < 360 && corners[1][1] < 360);
  assert.ok(corners[2][1] > 600 && corners[3][1] > 600);
});

test('degenerate clicks reject instead of producing out-of-range corners', () => {
  const cases = [
    // Nearly parallel sides collapse the homography denominator.
    [[600, 380], [640, 380], [900, 520], [380, 520]],
    // Collinear far points.
    [[420, 380], [860, 380], [420, 380.5], [380, 520]],
    // Duplicate points.
    [[420, 380], [860, 380], [420, 380], [380, 520]],
    // Wrong order.
    [[420, 380], [860, 380], [380, 520], [900, 520]],
    // Inverted far line produces wildly far corners.
    [[413, 381], [832, 338], [949, 577], [221, 615]],
  ];
  for (const points of cases) {
    assert.throws(() => extendService(points), /Error|标定|外推/);
  }
});

test('every accepted extrapolation stays within the server coordinate limit and is convex', () => {
  // Deterministic pseudo-random sweep over realistic click jitter.
  let seed = 12345;
  const random = () => ((seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648);
  const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]);
  for (let i = 0; i < 3000; i++) {
    const jitter = () => (random() - 0.5) * 60;
    const base = [[430, 360], [850, 360], [1000, 600], [280, 600]];
    const points = base.map(([x, y]) => [x + jitter(), y + jitter()]);
    let corners;
    try {
      corners = extendService(points);
    } catch {
      continue;
    }
    for (const [x, y] of corners) {
      assert.ok(Number.isFinite(x) && Number.isFinite(y), `non-finite for ${JSON.stringify(points)}`);
      assert.ok(Math.abs(x) < 5000 && Math.abs(y) < 5000, `out of range for ${JSON.stringify(points)}`);
    }
    const signs = corners.map((p, j) => Math.sign(cross(p, corners[(j + 1) % 4], corners[(j + 2) % 4])));
    assert.equal(new Set(signs).size, 1, `non-convex for ${JSON.stringify(points)}`);
  }
});
