'use strict';
// Pose data is separate from review edits; old analyses still play without it.
let pose = null,
  tracks = [],
  swingList = [],
  rig = new Map(),
  rawPose = null;
const limbs = [
  [5, 6],
  [5, 7],
  [7, 9],
  [6, 8],
  [8, 10],
  [5, 11],
  [6, 12],
  [11, 12],
  [11, 13],
  [13, 15],
  [12, 14],
  [14, 16],
];
const midpoint = (a, b) => a.map((x, i) => (x + b[i]) / 2);
const mix3 = (a, b, t) => a.map((x, i) => x + (b[i] - x) * t);
const playerLabel = (i) => (i % 2 ? 'B' : 'A') + (data.doubles ? (i < 2 ? '1' : '2') : '');
const teamColor = (i) =>
  getComputedStyle(document.documentElement)
    .getPropertyValue(i % 2 ? '--b' : '--a')
    .trim();
function syncPose() {
  pose =
    rawPose &&
    !!rawPose.doubles === !!data.doubles &&
    JSON.stringify(rawPose.camera || []) === JSON.stringify(data.camera || []) &&
    JSON.stringify(rawPose.corners) === JSON.stringify(data.corners)
      ? rawPose
      : null;
  tracks = pose ? pose.tracks.map((rows) => new Map(rows.map((r) => [r[0], r]))) : [];
  rig = new Map((pose?.rig || []).map((r) => [r[0], r.slice(1)]));
  swingList = (pose?.events || []).filter((e) =>
    rows().some(
      (r) => e[0] >= r.start * fps() && e[0] <= r.end * fps() && (!r.land || e[0] < r.land[0] - nframes(3)),
    ),
  );
  for (const b of ['bones', 'figures', 'paths', 'swings']) $(b).hidden = !pose;
  $('swings').replaceChildren(
    new Option(`挥拍候选 · ${swingList.length} 次`, ''),
    ...swingList.map(([f, s]) => new Option(`${playerLabel(s)}　${clock(f / fps())}`, f)),
  );
  $('runPose').disabled = !data.corners || !canPose;
  $('runPose').textContent = !canPose
    ? '未安装姿态模型'
    : pose
      ? '重算姿态'
      : data.doubles
        ? '分析双打姿态'
        : '分析单打姿态';
  $('poseNote').textContent = pose
    ? `${pose.backend || 'OpenCV CPU'} · ${tracks.map((t, k) => playerLabel(k) + ' ' + t.size + ' 帧').join(' / ')}（含短时插值） · ${data.doubles ? '双打实验模式，交叉遮挡时编号可能互换。' : ''}手腕、拍头方向与深度为估算。`
    : !data.corners
      ? '请先标定球场。'
      : rawPose
        ? '场地标定或人数已变化，请重新分析姿态。'
        : '在场地设置中切换单双打。';
  $('poseLive').textContent = '';
  dirty = true;
}
function initPlayers() {
  $('wide').onclick = () => {
    main.classList.toggle('wide');
    $('wide').textContent = main.classList.contains('wide') ? '还原' : '放大';
    dirty = true;
  };
  for (const name of ['bones', 'figures', 'paths'])
    $(name).onclick = () => {
      $(name).classList.toggle('on');
      dirty = true;
    };
  $('swings').onchange = () => {
    if (!$('swings').value) return;
    const f = +$('swings').value;
    video.pause();
    cancel();
    seek(f / fps());
    $('swings').value = '';
    $('stage').scrollIntoView({ block: 'nearest' });
  };
  $('runPose').onclick = () => {
    video.pause();
    if (
      !confirm(
        '按单双打设置追踪双方。分析可能需要较长时间，请保持服务运行。完成后更新本场姿态，不改动比分和轨迹。继续？',
      )
    )
      return;
    run(async () => {
      busy('准备运动员分析');
      const key = await api(id + '/players', '');
      for (;;) {
        const s = await api(key + '/status');
        if (s.percent === 100) break;
        if (s.percent < 0) throw Error(s.text);
        busy(s.text, s.percent);
        await new Promise((r) => setTimeout(r, 950));
      }
      rawPose = await api(id + '/players');
      syncPose();
      loadInsights();
      notify('姿态分析已保存');
    });
  };
}
function nearbySwing(frame, side, radius = nframes(6)) {
  return swingList.find((e) => e[1] === side && Math.abs(e[0] - frame) <= radius);
}
function showMotion(f) {
  if (!pose) return;
  const labels = tracks.map((track, i) => {
    const player = track.get(f),
      side = playerLabel(i);
    if (!player) return side + ' 暂不可见';
    const event = nearbySwing(f, i, nframes(3));
    return `${side} ${event ? '· 疑似击球' : `${player[1].toFixed(1)}, ${player[2].toFixed(1)} m`}${player[3] ? ' · 插值' : ''}`;
  });
  $('poseLive').textContent = labels.join('　 /　 ');
}
function drawPlayers2D(c, f) {
  if (!pose || !active('bones') || mode) return;
  c.save();
  c.lineCap = 'round';
  c.lineJoin = 'round';
  tracks.forEach((track, side) => {
    const row = track.get(f);
    if (!row) return;
    const j = row[4],
      color = teamColor(side),
      event = nearbySwing(f, side, nframes(3));
    const valid = (k) => j[k][2] >= 0.26;
    c.globalAlpha = row[3] ? 0.55 : 0.92;
    c.setLineDash(row[3] ? [5, 5] : []);
    c.beginPath();
    for (const [a, b] of limbs) {
      if (!valid(a) || !valid(b)) continue;
      c.moveTo(...j[a].slice(0, 2));
      c.lineTo(...j[b].slice(0, 2));
    }
    c.strokeStyle = '#0a1524bb';
    c.lineWidth = 6;
    c.stroke();
    c.lineWidth = 3.5;
    c.strokeStyle = color;
    c.stroke();
    c.setLineDash([]);
    for (let i = 5; i <= 16; i++) {
      if (!valid(i)) continue;
      const hot = event && event[2] === i;
      c.beginPath();
      c.arc(j[i][0], j[i][1], hot ? 7 : 3.8, 0, 7);
      c.fillStyle = hot ? '#dfff7a' : '#fff';
      c.fill();
      c.lineWidth = 1.5;
      c.strokeStyle = color;
      c.stroke();
    }
  });
  c.restore();
}
// Scoreboard and rally badge rectangles in replay pixels.
function overlayBoxes() {
  const [k, x0, y0] = bounds(),
    o = overlay.getBoundingClientRect();
  return ['score', 'badge'].map((name) => {
    const b = $(name).getBoundingClientRect();
    return [(b.left - o.left - x0) / k, (b.top - o.top - y0) / k, b.width / k, b.height / k];
  });
}
// Camera motion (reference view -> current frame), interpolated between samples.
function cameraAt(f) {
  const cam = data.camera;
  if (!cam || !cam.length) return null;
  const hi = cam.findIndex((q) => q[0] >= f);
  if (hi === 0) return cam[0].slice(1);
  if (hi < 0) return cam[cam.length - 1].slice(1);
  const a = cam[hi - 1],
    b = cam[hi],
    t = (f - a[0]) / (b[0] - a[0]);
  return a.slice(1).map((value, i) => value + (b[i + 1] - value) * t);
}
// Recent footwork drawn on the floor of the real footage (last 3 s of this rally).
function drawPaths2D(c, f, r) {
  const H = data.floor;
  if (!pose || !H || mode || !active('paths')) return;
  const m = cameraAt(f),
    start = Math.ceil(r.start * fps()),
    tail = nframes(90);
  const project = (x, y) => {
    const w = H[2][0] * x + H[2][1] * y + H[2][2];
    if (w <= 0.02) return null;
    const u = (H[0][0] * x + H[0][1] * y + H[0][2]) / w,
      v = (H[1][0] * x + H[1][1] * y + H[1][2]) / w;
    return m ? [m[0] * u + m[1] * v + m[2], m[3] * u + m[4] * v + m[5]] : [u, v];
  };
  c.save();
  // Butt caps: overlapping round caps would show as darker beads on a translucent line.
  c.lineCap = 'butt';
  c.lineJoin = 'round';
  tracks.forEach((track, side) => {
    const color = teamColor(side);
    let prev = null,
      foot = null;
    for (let n = Math.max(start, f - tail); n <= f; n++) {
      const row = track.get(n),
        p = row && project(row[1], row[2]);
      if (!p) {
        prev = null;
        continue;
      }
      if (prev) {
        // Thin, translucent and fading: it hints at footwork without covering the court.
        c.globalAlpha = 0.1 + 0.42 * (1 - (f - n) / (tail + 1));
        c.beginPath();
        c.moveTo(prev[0], prev[1]);
        c.lineTo(p[0], p[1]);
        c.strokeStyle = color;
        c.lineWidth = 1.5;
        c.stroke();
      }
      prev = p;
      if (n === f) foot = p;
    }
    if (foot) {
      c.globalAlpha = 0.5;
      c.beginPath();
      c.ellipse(foot[0], foot[1], 13, 4.5, 0, 0, 7);
      c.strokeStyle = color;
      c.lineWidth = 1.5;
      c.stroke();
    }
  });
  c.restore();
}
// Anchor above the head from face keypoints, so a raised racket arm does not push the card around.
function headAnchor(j) {
  const head = [0, 1, 2, 3, 4].filter((k) => j[k][2] >= 0.26);
  const shoulder = midpoint(j[5], j[6]),
    hip = midpoint(j[11], j[12]);
  const torso = Math.max(24, Math.hypot(shoulder[0] - hip[0], shoulder[1] - hip[1]));
  if (!head.length) return [shoulder[0], shoulder[1] - torso * 0.6];
  return [
    head.reduce((s, k) => s + j[k][0], 0) / head.length,
    Math.min(...head.map((k) => j[k][1])) - torso * 0.22,
  ];
}
// Current score of the end this player is on: the number the scoreboard shows for it.
// In doubles both partners show the same team score.
function endScore(side, f, r) {
  const settled = f >= (r.land ? r.land[0] : r.end * fps() - 0.04);
  const s = score(idx + (settled ? 1 : 0), !settled);
  return s.swapped ? (side % 2 ? s.a : s.b) : side % 2 ? s.b : s.a;
}
// One card per player, following the head: name, score, and launch speed shortly after a hit.
function drawCards(c, f, r) {
  if (!pose || mode) return;
  const speeds = active('speedTag');
  if (!speeds && !active('bones')) return;
  const fixed = overlayBoxes(),
    placed = [...fixed];
  c.save();
  c.textAlign = 'left';
  c.textBaseline = 'alphabetic';
  tracks.forEach((track, side) => {
    const row = track.get(f);
    if (!row) return;
    // Speed is shown only ~1.5 s after the hit, so it is never read as a live value.
    const shot = speeds
      ? launches.findLast(
          (q) =>
            q.player === side && q.frame <= f && f - q.frame <= nframes(45) && q.frame >= r.start * fps(),
        )
      : null;
    const known = !!shot && typeof shot.launch === 'number',
      fresh = !!shot,
      name = playerLabel(side),
      value = known ? String(shot.launch) : '',
      points = String(endScore(side, f, r));
    const fonts = [
      '700 16px Microsoft YaHei, Segoe UI, sans-serif',
      '700 21px Segoe UI, Microsoft YaHei, sans-serif',
      '600 12px Segoe UI, sans-serif',
      '600 12px Microsoft YaHei, Segoe UI, sans-serif',
    ];
    c.font = fonts[0];
    const nameW = c.measureText(name).width,
      pointsW = c.measureText(points).width;
    c.font = fonts[1];
    const valueW = value ? c.measureText(value).width : 0;
    c.font = fonts[2];
    const unitW = known ? c.measureText('km/h').width : 0;
    c.font = fonts[3];
    const tagW = c.measureText('分').width;
    const nameX = 12,
      sepX = nameX + nameW + 9,
      pointsX = sepX + 10,
      valueX = pointsX + pointsW + 2 + tagW + 10;
    const w = valueX + (value ? valueW : 0) + (known ? 4 + unitW : 0) + 10,
      h = 30;
    const [ax, ay] = headAnchor(row[4]);
    let x = Math.max(4, Math.min(1280 - w - 4, ax - w / 2)),
      y = Math.max(4, ay - h - 9);
    const hits = (b) =>
      x < b[0] + b[2] + 4 && b[0] < x + w + 4 && y < b[1] + b[3] + 3 && b[1] < y + h + 3;
    // Never sit under the scoreboard or rally badge: slide toward the middle, else below.
    for (const b of fixed) {
      if (!hits(b)) continue;
      x = Math.max(4, Math.min(1280 - w - 4, b[0] < 640 ? b[0] + b[2] + 8 : b[0] - w - 8));
      if (hits(b)) y = b[1] + b[3] + 6;
    }
    // Stack upward when two heads are close (doubles), instead of overlapping.
    while (y > 4 && placed.some(hits)) y = Math.max(4, y - h - 4);
    placed.push([x, y, w, h]);
    const color = teamColor(side),
      px = Math.max(x + 9, Math.min(x + w - 9, ax));
    c.globalAlpha = row[3] ? 0.6 : 1;
    c.fillStyle = '#0a121fb8';
    c.beginPath();
    c.moveTo(px - 5, y + h - 0.5);
    c.lineTo(px + 5, y + h - 0.5);
    c.lineTo(px, y + h + 6);
    c.fill();
    c.beginPath();
    if (c.roundRect) c.roundRect(x, y, w, h, 7);
    else c.rect(x, y, w, h);
    c.fill();
    if (fresh) {
      c.shadowColor = '#ffc400b0';
      c.shadowBlur = 10;
    }
    c.lineWidth = fresh ? 2 : 1.2;
    c.strokeStyle = fresh ? '#ffe23d' : color;
    c.stroke();
    c.shadowBlur = 0;
    c.fillStyle = color;
    c.fillRect(x + 4, y + 7, 3, h - 14);
    c.shadowColor = '#000c';
    c.shadowBlur = 3;
    c.font = fonts[0];
    c.fillStyle = '#fff';
    c.fillText(name, x + nameX, y + 21);
    c.shadowBlur = 0;
    c.fillStyle = '#ffffff59';
    c.fillRect(x + sepX, y + 8, 1, h - 16);
    c.shadowBlur = 3;
    c.fillText(points, x + pointsX, y + 21);
    c.font = fonts[3];
    c.fillStyle = '#c9d3de';
    c.fillText('分', x + pointsX + pointsW + 2, y + 20);
    if (value) {
      c.font = fonts[1];
      c.fillStyle = '#ffe23d';
      c.fillText(value, x + valueX, y + 22);
      if (known) {
        c.font = fonts[2];
        c.fillStyle = '#ffe98a';
        c.fillText('km/h', x + valueX + valueW + 4, y + 21);
      }
    }
    c.shadowBlur = 0;
  });
  c.restore();
}
function drawPlayers3D(c, f, p, k, line, r) {
  if (!pose || !active('figures')) return;
  c.save();
  c.lineCap = 'round';
  c.lineJoin = 'round';
  const dot = (q, radius, color) => {
    c.beginPath();
    c.arc(...p(q), radius, 0, Math.PI * 2);
    c.fillStyle = color;
    c.fill();
  };
  tracks.forEach((track, side) => {
    const row = track.get(f);
    if (!row) return;
    const [, x, y, interpolated, j, b] = row,
      color = teamColor(side);
    const event = nearbySwing(f, side, nframes(8));
    if (active('paths')) {
      let prev = null;
      const tail = nframes(66),
        step = nframes(2);
      for (let n = Math.max(Math.ceil(r.start * fps()), f - tail); n <= f; n += step) {
        const a = track.get(n);
        if (!a) {
          prev = null;
          continue;
        }
        const q = a.slice(1, 3);
        c.globalAlpha = 0.55 * (1 - (f - n) / (tail + 4));
        if (prev) line([prev, q], color, 1.6);
        prev = q;
      }
    }
    c.globalAlpha = interpolated ? 0.62 : 1;
    const unit = Math.max(1.4, k * 0.085);
    const hip = midpoint(b[11], b[12]),
      neck = midpoint(b[5], b[6]);
    const head = neck.map((a, i) => a + (a - hip[i]) * 0.32);
    head[2] = neck[2] + 0.2;
    dot([x, y, 0], unit * 2.6, '#06131888');
    for (const [a, d] of limbs) {
      if (j[a][2] < 0.22 || j[d][2] < 0.22) continue;
      const width = unit * (a >= 11 ? 1.62 : 1.23);
      line([b[a], b[d]], '#071622', width + 1.9);
      line([b[a], b[d]], a >= 11 ? '#ced7df' : color, width);
    }
    line([hip, neck], color, unit * 3.3);
    line([b[5], b[6], b[12], b[11]], color, 1, color);
    line([neck, head], '#ecdfc5', unit * 1.5);
    dot(head, unit * 1.65, '#102131');
    dot(head, unit * 1.3, '#ffe4c5');
    const [lx, ly] = p([x, y, 0]);
    c.font = 'bold 12px Segoe UI';
    c.textAlign = 'center';
    c.fillStyle = '#fff';
    c.fillText(playerLabel(side), lx, ly + 16);
    if (!event) return;
    const [at, , hand, ...target] = event,
      wrist = b[hand],
      elbow = b[hand - 2];
    if (j[hand][2] < 0.25) return;
    const dt = f - at,
      blend = Math.max(0, 1 - Math.abs(dt) / nframes(7));
    const unitVec = (vec) => vec.map((t) => t / (Math.hypot(...vec) || 1));
    const dir = unitVec(wrist.map((u, i) => u - elbow[i]));
    const hitDir = unitVec(target.map((u, i) => u - track.get(at)[5][hand][i]));
    const shaft = unitVec(mix3(dir, hitDir, blend));
    const tip = wrist.map((u, i) => u + 0.62 * shaft[i]);
    line([wrist, tip], '#0b141b', unit + 1.7);
    line([wrist, tip], '#f8f4de', Math.max(1, unit * 0.65));
    const [tx, ty] = p(tip),
      [wx, wy] = p(wrist);
    c.beginPath();
    c.ellipse(tx, ty, k * 0.16, k * 0.105, Math.atan2(ty - wy, tx - wx), 0, 7);
    c.fillStyle = '#fffff036';
    c.fill();
    c.lineWidth = Math.max(1.4, k * 0.04);
    c.strokeStyle = '#ffedc2';
    c.stroke();
    if (Math.abs(dt) < nframes(3)) {
      c.beginPath();
      c.arc(tx, ty, 8 + Math.abs(dt) * 2, 0, 7);
      c.strokeStyle = '#e2ff84';
      c.stroke();
    }
  });
  c.restore();
}
