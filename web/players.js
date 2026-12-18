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
    rows().some((r) => e[0] >= r.start * 30 && e[0] <= r.end * 30 && (!r.land || e[0] < r.land[0] - 3)),
  );
  for (const b of ['bones', 'figures', 'paths', 'swings']) $(b).hidden = !pose;
  $('swings').replaceChildren(
    new Option(`挥拍候选 · ${swingList.length} 次`, ''),
    ...swingList.map(([f, s]) => new Option(`${playerLabel(s)}　${clock(f / 30)}`, f)),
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
    seek(f / 30);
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
function nearbySwing(frame, side, radius = 6) {
  return swingList.find((e) => e[1] === side && Math.abs(e[0] - frame) <= radius);
}
function showMotion(f) {
  if (!pose) return;
  const labels = tracks.map((track, i) => {
    const player = track.get(f),
      side = playerLabel(i);
    if (!player) return side + ' 暂不可见';
    const event = nearbySwing(f, i, 3);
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
      event = nearbySwing(f, side, 3);
    const valid = (k) => j[k][2] >= 0.26;
    const shoulder = midpoint(j[5], j[6]);
    const topY = Math.min(...j.filter((q, k) => valid(k)).map((q) => q[1]));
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
    const x = shoulder[0] - 17,
      y = Math.max(5, topY - 40);
    c.fillStyle = '#101923ee';
    c.fillRect(x, y, event ? 112 : 44, 28);
    c.fillStyle = color;
    c.fillRect(x, y, 5, 28);
    c.font = 'bold 17px Microsoft YaHei';
    c.fillStyle = '#fff';
    c.fillText(playerLabel(side) + (event ? ' · 挥拍' : ''), x + 11, y + 20);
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
    const event = nearbySwing(f, side, 8);
    if (active('paths')) {
      let prev = null;
      for (let n = Math.max(Math.ceil(r.start * 30), f - 66); n <= f; n += 2) {
        const a = track.get(n);
        if (!a) {
          prev = null;
          continue;
        }
        const q = a.slice(1, 3);
        c.globalAlpha = 0.85 * (1 - (f - n) / 70);
        if (prev) line([prev, q], color, 2.8);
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
      blend = Math.max(0, 1 - Math.abs(dt) / 7);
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
    if (Math.abs(dt) < 3) {
      c.beginPath();
      c.arc(tx, ty, 8 + Math.abs(dt) * 2, 0, 7);
      c.strokeStyle = '#e2ff84';
      c.stroke();
    }
  });
  c.restore();
}
