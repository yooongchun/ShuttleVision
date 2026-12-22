'use strict';
// Player movement heatmap over the real footage and the 3D court. The fine
// grid (20 cells/m, 35 cm dwell radius) keeps the paused-hover readout exact;
// the painted heat map aggregates it into 0.25 m blocks so it follows the court
// perspective in both views.
const heatScale = 20; // cells per metre
const heatGrid = { width: 180, height: 340 };
const heatBlock = 5; // cells per painted block -> 0.25 m
const heatBlockW = Math.ceil(heatGrid.width / heatBlock);
const heatBlockH = Math.ceil(heatGrid.height / heatBlock);
const heatAlpha = 0.5;
let footHeat = null;
let footHeatProjection = null;

function footHeatColor(t) {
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

// "移动热力" in the 3D header and "移动热力图" in the athlete row are views
// of the same movement-heat switch, so both views stay in sync.
function setMovementHeat(on) {
  for (const id of ['courtHeat', 'movementHeat']) {
    const el = $(id);
    if (!el) continue;
    if (el.classList.contains('on') !== on) el.classList.toggle('on');
    el.setAttribute('aria-pressed', on);
  }
  dirty = true;
}

function initFootHeat() {
  for (const id of ['heatToggle', 'courtHeat', 'movementHeat']) {
    const el = $(id);
    if (!el) continue;
    el.onclick = () => {
      if (id === 'heatToggle') {
        const on = el.classList.toggle('on');
        el.setAttribute('aria-pressed', on);
        dirty = true;
      } else {
        setMovementHeat(!el.classList.contains('on'));
      }
    };
  }
  $('heatPlayer').onchange = () => {
    dirty = true;
    if (step() === 5) renderInsights();
  };
  overlay.addEventListener('pointermove', (e) => {
    if (!footHeat || $('heatKey').hidden || !video.paused) return;
    const d = window.devicePixelRatio || 1;
    const p = footHeat.toFloor.transformPoint({ x: e.offsetX * d, y: e.offsetY * d });
    const { width, height } = heatGrid;
    const u = Math.floor(width / 2 + (p.x / p.w) * heatScale),
      v = Math.floor(height / 2 - (p.y / p.w) * heatScale);
    const count = p.w > 0 && u >= 0 && u < width && v >= 0 && v < height ? footHeat.counts[v * width + u] : 0;
    $('heatTime').textContent = count ? `此处累计 ${(count / fps()).toFixed(2)} 秒` : '';
  });
  overlay.addEventListener('pointerleave', () => ($('heatTime').textContent = ''));
}

function syncFootHeat() {
  footHeat = null;
  const player = $('heatPlayer'),
    previous = player.value;
  const unavailable = !pose || !data.floor || !tracks.length;
  for (const id of ['heatToggle', 'courtHeat', 'movementHeat']) {
    const el = $(id);
    if (el) el.hidden = unavailable;
  }
  if (unavailable) return;
  player.replaceChildren(
    ...tracks.map((_, i) => new Option(`${playerLabel(i)}${data.workflow.focus === i ? ' · 我' : ''}`, i)),
    new Option('全部球员', 'all'),
  );
  player.value = previous && (previous === 'all' || +previous < tracks.length)
    ? previous : String(data.workflow.focus ?? 'all');
}

// Cache each player's line in the reference view. Rebuild on rewind or filter changes.
function updateFootHeat(state, f, scope, player) {
  const { width, height } = heatGrid,
    rate = fps();
  if (!state || state.player !== player || state.scope !== scope || f < state.frame) {
    const paths = [];
    tracks.forEach((track, side) => {
      if (player === 'all' || +player === side) paths.push({ track, side, line: new Path2D(), last: -1 });
    });
    state = {
      player,
      scope,
      paths,
      frame: -1,
      peak: 0,
      blockPeak: 0,
      counts: new Uint32Array(width * height),
      blocks: new Uint32Array(heatBlockW * heatBlockH),
    };
  }
  const radius = Math.round(0.35 * heatScale);
  const r = scope;
  const first = Math.round(r.start * rate);
  const start = Math.max(state.frame + 1, first);
  const end = Math.min(f, Math.round(r.end * rate) - 1, r.land?.[0] ?? Infinity);
  for (let n = start; n <= end; n++) {
    for (const path of state.paths) {
      const row = path.track.get(n);
      if (!row) continue;
      const p = projectFoot(row[1], row[2]);
      if (p) {
        if (n === first || path.last !== n - 1) path.line.moveTo(...p);
        else path.line.lineTo(...p);
        path.last = n;
      }
      // The 35 cm hit area is for time queries only, never painted on the floor.
      const x = Math.floor(width / 2 + row[1] * heatScale);
      const y = Math.floor(height / 2 - row[2] * heatScale);
      for (let dy = -radius; dy <= radius; dy++) {
        if (y + dy < 0 || y + dy >= height) continue;
        const dx = Math.floor(Math.sqrt(radius * radius - dy * dy));
        const line = (y + dy) * width;
        const blockLine = Math.floor((y + dy) / heatBlock) * heatBlockW;
        for (let u = Math.max(0, x - dx); u <= Math.min(width - 1, x + dx); u++) {
          state.peak = Math.max(state.peak, ++state.counts[line + u]);
          const bi = blockLine + Math.floor(u / heatBlock);
          const b = ++state.blocks[bi];
          if (b > state.blockPeak) state.blockPeak = b;
        }
      }
    }
  }
  state.frame = f;
  return state;
}

// Precompute the court-grid block outlines in the reference view once per floor.
function footHeatQuads() {
  if (footHeatProjection && footHeatProjection.floor === data.floor) return footHeatProjection.quads;
  const quads = new Array(heatBlockW * heatBlockH);
  for (let by = 0; by < heatBlockH; by++) {
    const gy0 = by * heatBlock,
      gy1 = Math.min(heatGrid.height, gy0 + heatBlock);
    const y1 = (heatGrid.height / 2 - gy0) / heatScale,
      y0 = (heatGrid.height / 2 - gy1) / heatScale;
    for (let bx = 0; bx < heatBlockW; bx++) {
      const gx0 = bx * heatBlock,
        gx1 = Math.min(heatGrid.width, gx0 + heatBlock);
      const x0 = (gx0 - heatGrid.width / 2) / heatScale,
        x1 = (gx1 - heatGrid.width / 2) / heatScale;
      const p1 = projectFoot(x0, y1),
        p2 = projectFoot(x1, y1),
        p3 = projectFoot(x1, y0),
        p4 = projectFoot(x0, y0);
      quads[by * heatBlockW + bx] =
        p1 && p2 && p3 && p4
          ? [p1[0], p1[1], p2[0], p2[1], p3[0], p3[1], p4[0], p4[1]]
          : null;
    }
  }
  footHeatProjection = { floor: data.floor, quads };
  return quads;
}

function drawFootHeatMap(c, state) {
  if (!state || !state.blockPeak || !data.floor) return;
  const quads = footHeatQuads();
  c.save();
  c.globalAlpha = heatAlpha;
  for (let by = 0; by < heatBlockH; by++) {
    const row = by * heatBlockW;
    for (let bx = 0; bx < heatBlockW; bx++) {
      const v = state.blocks[row + bx];
      if (!v) continue;
      const q = quads[row + bx];
      if (!q) continue;
      c.fillStyle = footHeatColor(v / state.blockPeak);
      c.beginPath();
      c.moveTo(q[0], q[1]);
      c.lineTo(q[2], q[3]);
      c.lineTo(q[4], q[5]);
      c.lineTo(q[6], q[7]);
      c.closePath();
      c.fill();
    }
  }
  c.restore();
}

// Paint the same 0.25 m blocks on the 3D court floor. `p` projects
// [x, y, z] court metres to canvas pixels using the current orbit view.
function drawFootHeatMap3D(c, state, p) {
  if (!state || !state.blockPeak || !data.floor || typeof p !== 'function') return;
  c.save();
  c.beginPath();
  c.moveTo(...p([-3.05, 6.7, 0]));
  c.lineTo(...p([3.05, 6.7, 0]));
  c.lineTo(...p([3.05, -6.7, 0]));
  c.lineTo(...p([-3.05, -6.7, 0]));
  c.closePath();
  c.clip();
  c.globalAlpha = heatAlpha;
  const halfW = heatGrid.width / 2,
    halfH = heatGrid.height / 2;
  for (let by = 0; by < heatBlockH; by++) {
    const gy0 = by * heatBlock,
      gy1 = Math.min(heatGrid.height, gy0 + heatBlock);
    const yTop = (halfH - gy0) / heatScale,
      yBottom = (halfH - gy1) / heatScale;
    if (yTop < -6.7 || yBottom > 6.7) continue;
    const row = by * heatBlockW;
    for (let bx = 0; bx < heatBlockW; bx++) {
      const v = state.blocks[row + bx];
      if (!v) continue;
      const gx0 = bx * heatBlock,
        gx1 = Math.min(heatGrid.width, gx0 + heatBlock);
      const xLeft = (gx0 - halfW) / heatScale,
        xRight = (gx1 - halfW) / heatScale;
      if (xRight < -3.05 || xLeft > 3.05) continue;
      c.fillStyle = footHeatColor(v / state.blockPeak);
      c.beginPath();
      c.moveTo(...p([xLeft, yTop, 0]));
      c.lineTo(...p([xRight, yTop, 0]));
      c.lineTo(...p([xRight, yBottom, 0]));
      c.lineTo(...p([xLeft, yBottom, 0]));
      c.closePath();
      c.fill();
    }
  }
  c.restore();
}

function drawFootLines(c, state) {
  c.globalAlpha = 0.52;
  for (const { side, line } of state.paths) {
    c.strokeStyle = teamColor(side);
    c.stroke(line);
  }
}

function updateFootReadout(player, state) {
  $('heatTime').textContent = '';
  $('heatLabel').textContent = `${player === 'all' ? '全部' : playerLabel(+player)} · 本回合`;
  $('heatPeak').textContent = state.peak ? `最长停留 ${(state.peak / fps()).toFixed(2)} 秒` : '暂无站位';
}

function rememberFootTransform(c, state) {
  // Use the same viewport and camera transform as the lines for pointer queries.
  const [[a, b, x], [d, e, y], [g, h, w]] = data.floor;
  const floor = new DOMMatrix([a, d, 0, g, b, e, 0, h, 0, 0, 1, 0, x, y, 0, w]);
  state.toFloor = c.getTransform().multiply(floor).inverse();
}
