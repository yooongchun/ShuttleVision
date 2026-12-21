'use strict';
// Shuttle trajectory heatmap on the 3D court floor, accumulated up to the
// current frame of the active rally. Mirrors the footwork heatmap's per-rally,
// incremental accumulation, but paints colour density on the 3D floor.
const TRAIL_SCALE = 12; // cells per metre
const TRAIL_MARGIN = 0.4; // metres beyond the court, so out-flights still count
const TRAIL_W = Math.round((6.1 + 2 * TRAIL_MARGIN) * TRAIL_SCALE);
const TRAIL_H = Math.round((13.4 + 2 * TRAIL_MARGIN) * TRAIL_SCALE);
const TRAIL_X0 = -(3.05 + TRAIL_MARGIN); // metres of the left grid edge
const TRAIL_Y0 = 6.7 + TRAIL_MARGIN; // metres of the top grid edge
let trailHeat = null;

function trailHeatColor(t) {
  // t in [0,1]: blue -> teal -> yellow -> red.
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

function updateTrailHeat(f, r) {
  const rate = fps();
  if (!trailHeat || trailHeat.rally !== r.uid || f < trailHeat.frame) {
    trailHeat = { rally: r.uid, frame: -1, peak: 0, counts: new Uint32Array(TRAIL_W * TRAIL_H) };
  }
  const first = Math.round(r.start * rate);
  const start = Math.max(trailHeat.frame + 1, first);
  const end = Math.min(f, Math.round(r.end * rate) - 1, r.land?.[0] ?? Infinity);
  for (let n = start; n <= end; n++) {
    const xyz = (pose && rig.get(n)) || spaceMap.get(n);
    if (!xyz) continue;
    const cx = Math.floor((xyz[0] - TRAIL_X0) * TRAIL_SCALE);
    const cy = Math.floor((TRAIL_Y0 - xyz[1]) * TRAIL_SCALE);
    if (cx < 0 || cx >= TRAIL_W || cy < 0 || cy >= TRAIL_H) continue;
    const k = cy * TRAIL_W + cx;
    trailHeat.peak = Math.max(trailHeat.peak, ++trailHeat.counts[k]);
  }
  trailHeat.frame = f;
  return trailHeat;
}

function drawTrailHeat(c, frame, r, p) {
  const key = $('trailHeatKey');
  if (!active('trailHeat')) {
    trailHeat = null;
    if (key) key.hidden = true;
    return;
  }
  const h = updateTrailHeat(frame, r);
  if (key) {
    key.hidden = false;
    key.textContent = h.peak ? `球路热力 · 最热处 ${h.peak} 帧` : '球路热力 · 暂无拟合';
  }
  if (!h.peak) return;
  const cell = 1 / TRAIL_SCALE;
  c.save();
  c.globalAlpha = 0.55;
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

function initTrailHeat() {
  $('trailHeat').onclick = () => {
    $('trailHeat').setAttribute('aria-pressed', $('trailHeat').classList.toggle('on'));
    dirty = true;
  };
}
