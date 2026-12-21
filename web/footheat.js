'use strict';
// Only the paused dwell-time readout uses a grid. Draw the original, unquantized paths.
const heatScale = 20; // cells per metre
const heatGrid = { width: 180, height: 340 };
let footHeat = null;

function initFootHeat() {
  $('heatToggle').onclick = () => {
    const on = $('heatToggle').classList.toggle('on');
    $('heatToggle').setAttribute('aria-pressed', on);
    $('heatPlayer').hidden = $('heatScope').hidden = !on;
    dirty = true;
  };
  $('heatPlayer').onchange = $('heatScope').onchange = () => (dirty = true);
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
  $('heatToggle').hidden = !pose || !data.floor || !tracks.length;
  player.hidden = $('heatScope').hidden = $('heatToggle').hidden || !active('heatToggle');
  if ($('heatToggle').hidden) return;
  player.replaceChildren(
    ...tracks.map((_, i) => new Option(`${playerLabel(i)}${data.workflow.focus === i ? ' · 我' : ''}`, i)),
    new Option('全部球员', 'all'),
  );
  if (previous && (previous === 'all' || +previous < tracks.length)) player.value = previous;
  else if (data.workflow.focus !== null) player.value = data.workflow.focus;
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
    state = { player, scope, paths, frame: -1, peak: 0, counts: new Uint32Array(width * height) };
  }
  const radius = Math.round(0.35 * heatScale);
  for (const r of scope ? [scope] : rows()) {
    const first = Math.round(r.start * rate);
    const start = Math.max(state.frame + 1, first);
    if (start > f) break;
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
          for (let u = Math.max(0, x - dx); u <= Math.min(width - 1, x + dx); u++) {
            state.peak = Math.max(state.peak, ++state.counts[line + u]);
          }
        }
      }
    }
  }
  state.frame = f;
  return state;
}

function drawFootHistory(c, f, rally) {
  const player = $('heatPlayer').value,
    scope = $('heatScope').value === 'rally' ? rally : null;
  footHeat = updateFootHeat(footHeat, f, scope, player);
  c.globalAlpha = 0.52;
  for (const { side, line } of footHeat.paths) {
    c.strokeStyle = teamColor(side);
    c.stroke(line);
  }
  $('heatTime').textContent = '';
  $('heatLabel').textContent = `${player === 'all' ? '全部' : playerLabel(+player)} · ${scope ? '本回合' : '全部已选'}`;
  $('heatPeak').textContent = footHeat.peak ? `最长停留 ${(footHeat.peak / fps()).toFixed(2)} 秒` : '暂无站位';
  // Use the same viewport and camera transform as the lines for pointer queries.
  const [[a, b, x], [d, e, y], [g, h, w]] = data.floor;
  const floor = new DOMMatrix([a, d, 0, g, b, e, 0, h, 0, 0, 1, 0, x, y, 0, w]);
  footHeat.toFloor = c.getTransform().multiply(floor).inverse();
}
