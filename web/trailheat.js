'use strict';
// Shuttle trajectory heatmaps, accumulated up to the current frame of the active
// rally and toggled by the "轨迹热力" button. The 3D court paints colour density
// on the floor (court metres); the 2D replay overlay paints the same density in
// image pixels so it works even before the court is calibrated.

// --- shared colour ramp: blue -> teal -> yellow -> red ---
function trailHeatColor(t) {
  const stops = [
    [0, 36, 88, 168],
    [0.4, 44, 178, 134],
    [0.72, 220, 216, 62],
    [1, 234, 84, 44],
  ];
  let i = 0;
  while (i < stops.length - 2 && t > stops[i + 1][0]) i++;
  const [t0, r0, g0, b0] = stops[i],
    [t1, r1, g1, b1] = stops[i + 1];
  const u = Math.max(0, Math.min(1, (t - t0) / (t1 - t0)));
  const r = Math.round(r0 + (r1 - r0) * u),
    g = Math.round(g0 + (g1 - g0) * u),
    b = Math.round(b0 + (b1 - b0) * u);
  return `rgb(${r},${g},${b})`;
}

function stampHeat(counts, w, h, cx, cy, radius, peak) {
  for (let dy = -radius; dy <= radius; dy++) {
    const y = cy + dy;
    if (y < 0 || y >= h) continue;
    const dx = Math.floor(Math.sqrt(radius * radius - dy * dy));
    const row = y * w;
    for (let x = Math.max(0, cx - dx); x <= Math.min(w - 1, cx + dx); x++) {
      peak = Math.max(peak, ++counts[row + x]);
    }
  }
  return peak;
}

// --- 3D court heatmap (court metres) ---
const TRAIL_SCALE = 12;
const TRAIL_MARGIN = 0.4;
const TRAIL_W = Math.round((6.1 + 2 * TRAIL_MARGIN) * TRAIL_SCALE);
const TRAIL_H = Math.round((13.4 + 2 * TRAIL_MARGIN) * TRAIL_SCALE);
const TRAIL_X0 = -(3.05 + TRAIL_MARGIN);
const TRAIL_Y0 = 6.7 + TRAIL_MARGIN;
let trailHeat3D = null;

function updateTrailHeat3D(f, r) {
  const rate = fps();
  if (!trailHeat3D || trailHeat3D.rally !== r.uid || f < trailHeat3D.frame) {
    trailHeat3D = { rally: r.uid, frame: -1, peak: 0, counts: new Uint32Array(TRAIL_W * TRAIL_H) };
  }
  const first = Math.round(r.start * rate);
  const start = Math.max(trailHeat3D.frame + 1, first);
  const end = Math.min(f, Math.round(r.end * rate) - 1, r.land?.[0] ?? Infinity);
  for (let n = start; n <= end; n++) {
    const xyz = (pose && rig.get(n)) || spaceMap.get(n);
    if (!xyz) continue;
    const cx = Math.floor((xyz[0] - TRAIL_X0) * TRAIL_SCALE);
    const cy = Math.floor((TRAIL_Y0 - xyz[1]) * TRAIL_SCALE);
    if (cx < 0 || cx >= TRAIL_W || cy < 0 || cy >= TRAIL_H) continue;
    trailHeat3D.peak = stampHeat(trailHeat3D.counts, TRAIL_W, TRAIL_H, cx, cy, 1, trailHeat3D.peak);
  }
  trailHeat3D.frame = f;
  return trailHeat3D;
}

function drawTrailHeat(c, frame, r, p) {
  if (!active('trailHeat')) {
    trailHeat3D = null;
    return;
  }
  const h = updateTrailHeat3D(frame, r);
  if (!h.peak) return;
  const cell = 1 / TRAIL_SCALE;
  c.save();
  c.globalAlpha = 0.6;
  for (let cy = 0; cy < TRAIL_H; cy++) {
    const row = cy * TRAIL_W;
    const y = TRAIL_Y0 - cy * cell;
    for (let cx = 0; cx < TRAIL_W; cx++) {
      const v = h.counts[row + cx];
      if (!v) continue;
      const x = TRAIL_X0 + cx * cell;
      c.fillStyle = trailHeatColor(v / h.peak);
      c.beginPath();
      c.moveTo(...p([x, y, 0]));
      c.lineTo(...p([x + cell, y, 0]));
      c.lineTo(...p([x + cell, y - cell, 0]));
      c.lineTo(...p([x, y - cell, 0]));
      c.closePath();
      c.fill();
    }
  }
  c.restore();
}

// --- 2D replay heatmap (image pixels) ---
const TRAIL2D_CELL = 8;
let trailHeat2D = null;

function updateTrailHeat2D(f, r) {
  const rate = fps();
  const w = Math.ceil(1280 / TRAIL2D_CELL);
  const h = Math.ceil(data.height / TRAIL2D_CELL);
  if (!trailHeat2D || trailHeat2D.rally !== r.uid || f < trailHeat2D.frame || trailHeat2D.w !== w || trailHeat2D.h !== h) {
    trailHeat2D = { rally: r.uid, frame: -1, peak: 0, w, h, counts: new Uint32Array(w * h) };
  }
  const first = Math.round(r.start * rate);
  const start = Math.max(trailHeat2D.frame + 1, first);
  const end = Math.min(f, Math.round(r.end * rate) - 1, r.land?.[0] ?? Infinity);
  for (let n = start; n <= end; n++) {
    const p = pointMap.get(n);
    if (!p) continue;
    const cx = Math.floor(p[1] / TRAIL2D_CELL);
    const cy = Math.floor(p[2] / TRAIL2D_CELL);
    if (cx < 0 || cx >= w || cy < 0 || cy >= h) continue;
    trailHeat2D.peak = stampHeat(trailHeat2D.counts, w, h, cx, cy, 1, trailHeat2D.peak);
  }
  trailHeat2D.frame = f;
  return trailHeat2D;
}

function drawTrailHeat2D(c, f, r) {
  if (!active('trailHeat')) {
    trailHeat2D = null;
    return;
  }
  const h = updateTrailHeat2D(f, r);
  if (!h.peak) return;
  c.save();
  c.globalAlpha = 0.38;
  for (let cy = 0; cy < h.h; cy++) {
    const row = cy * h.w;
    const y = cy * TRAIL2D_CELL;
    for (let cx = 0; cx < h.w; cx++) {
      const v = h.counts[row + cx];
      if (!v) continue;
      const x = cx * TRAIL2D_CELL;
      c.fillStyle = trailHeatColor(v / h.peak);
      c.fillRect(x, y, TRAIL2D_CELL, TRAIL2D_CELL);
    }
  }
  c.restore();
}

function initTrailHeat() {
  $('trailHeat').onclick = () => {
    $('trailHeat').setAttribute('aria-pressed', $('trailHeat').classList.toggle('on'));
    dirty = true;
  };
}
