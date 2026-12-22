'use strict';
// Orbiting orthographic view in metres, centred below the net.
const arena = document.querySelector('#court');
let yaw, pitch, drag = null, zoom;
function resetCourt() {
  yaw = 1.2;
  pitch = 1.12;
  zoom = 1;
  dirty = true;
}
document.querySelector('#resetView').onclick = resetCourt;
arena.onpointerdown = (e) => {
  arena.setPointerCapture(e.pointerId);
  drag = [e.clientX, e.clientY, yaw, pitch];
};
arena.onpointermove = (e) => {
  if (!drag) return;
  yaw = drag[2] + (e.clientX - drag[0]) * 0.01;
  pitch = Math.max(0.06, Math.min(Math.PI / 2, drag[3] + (e.clientY - drag[1]) * 0.009));
  dirty = true;
};
arena.onlostpointercapture = () => (drag = null);
arena.onwheel = (e) => {
  e.preventDefault();
  zoom = Math.max(0.6, Math.min(2, zoom * Math.exp(-e.deltaY * 0.001)));
  dirty = true;
};
function sizeCanvas(el) {
  const w = el.clientWidth,
    h = el.clientHeight,
    d = window.devicePixelRatio || 1;
  if (el.width !== Math.round(w * d) || el.height !== Math.round(h * d)) {
    el.width = Math.round(w * d);
    el.height = Math.round(h * d);
  }
  const c = el.getContext('2d');
  c.setTransform(d, 0, 0, d, 0, 0);
  c.clearRect(0, 0, w, h);
  return [c, w, h];
}
function scene(frame, r) {
  const [c, w, h] = sizeCanvas(arena),
    cs = Math.cos(yaw),
    sn = Math.sin(yaw),
    sp = Math.sin(pitch),
    cp = Math.cos(pitch);
  const span = 6.1 * Math.abs(cs) + 13.4 * Math.abs(sn),
    deep = 13.4 * Math.abs(cs) + 6.1 * Math.abs(sn);
  const k = zoom * Math.min((w - 38) / span, (h - 25) / (deep * sp + 4.8 * cp));
  const p = ([x, y, z = 0]) => [
    w / 2 + k * (x * cs + y * sn),
    h / 2 + k * ((x * sn - y * cs) * sp + (2.4 - z) * cp),
  ];
  const line = (a, color, width = 1, fill = '') => {
    c.beginPath();
    a.forEach((q) => c.lineTo(...p(q)));
    if (fill) {
      c.closePath();
      c.fillStyle = fill;
      c.fill();
    }
    c.strokeStyle = color;
    c.lineWidth = width;
    c.stroke();
  };
  const rect = (x, y, X, Y, z = 0) => [
    [x, y, z],
    [X, y, z],
    [X, Y, z],
    [x, Y, z],
  ];
  for (let i = -9; i <= 9; i++) {
    line(
      [
        [i, -9],
        [i, 9],
      ],
      '#96acc012',
    );
    line(
      [
        [-9, i],
        [9, i],
      ],
      '#96acc012',
    );
  }
  line(rect(-3.05, -6.7, 3.05, 6.7), '#cceee5', 1.3, '#146558');
  if (pose && data.floor && !mode && active('movementHeat')) {
    const player = $('heatPlayer').value;
    if (!footHeat || footHeat.frame !== frame || footHeat.scope !== r || footHeat.player !== player)
      footHeat = updateFootHeat(footHeat, frame, r, player);
    drawFootHeatMap3D(c, footHeat, p);
  }
  for (let s of [-1, 1]) {
    for (let y of [1.98, 5.94])
      line(
        [
          [-3.05, s * y],
          [3.05, s * y],
        ],
        '#c7e7e3',
      );
    line(
      [
        [0, s * 1.98],
        [0, s * 6.7],
      ],
      '#c7e7e3',
    );
    line(
      [
        [s * 2.59, -6.7],
        [s * 2.59, 6.7],
      ],
      '#c7e7e3',
    );
    const [x, y] = p([0, s * 7.16]);
    c.font = 'bold 12px Segoe UI';
    c.textAlign = 'center';
    c.fillStyle = '#e7eff7';
    c.fillText(s < 0 ? 'A' : 'B', x, y + 4);
    line(
      [
        [s * 3.05, 0],
        [s * 3.05, 0, 1.55],
      ],
      '#d4e9ff',
      2,
    );
  }
  line(
    [
      [-3.05, 0, 0.77],
      [-3.05, 0, 1.55],
      [3.05, 0, 1.55],
      [3.05, 0, 0.77],
    ],
    '#adb9c8',
    1,
    '#152432ad',
  );
  for (let i = -3; i <= 3; i += 0.25)
    line(
      [
        [i, 0, 0.77],
        [i, 0, 1.55],
      ],
      '#dfeaf42d',
    );
  line(
    [
      [-3.05, 0, 1.55],
      [3.05, 0, 1.55],
    ],
    '#fff',
    1.6,
  );
  drawPlayers3D(c, frame, p, k, line);
  let prev = null,
    seen = false;
  const tail = active('tail') ? shuttleTail() : 0;
  for (let i = Math.max(0, frame - tail); i <= frame; i++) {
    const xyz = (pose && rig.get(i)) || spaceMap.get(i);
    if (!xyz || i < r.start * fps()) continue;
    if (prev && i - prev.i <= nframes(3) && prev.id === pointMap.get(i)?.[3]) {
      c.globalAlpha = (1 - (frame - i) / (tail + 1)) ** 1.4;
      line([prev.xyz, xyz], '#ddff76', 1.4);
    }
    prev = { xyz, id: pointMap.get(i)?.[3], i };
    c.globalAlpha = 1;
    if (frame === i) {
      seen = true;
      const [x, y] = p(xyz);
      c.setLineDash([3, 4]);
      line([xyz, xyz.slice(0, 2)], '#d1e59e');
      c.setLineDash([]);
      c.fillStyle = '#eeff9c';
      c.beginPath();
      c.arc(x, y, 3.2, 0, 7);
      c.fill();
    }
  }
  if (r.zone && frame >= r.land[0]) {
    c.beginPath();
    c.arc(...p(r.zone), 6, 0, 7);
    c.strokeStyle = '#fff';
    c.lineWidth = 2;
    c.stroke();
  }
  $('caption').textContent = !data.corners
    ? '标定后可拟合球路'
    : seen
      ? '轨迹拟合 · 拖动旋转'
      : '当前帧无拟合 · 拖动旋转';
}
