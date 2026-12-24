'use strict';
// Cartoon avatar masking for tracked players' faces. Mirrors
// shuttle/engines/avatar.py so the live preview and exported video match.
let avatarOn = false,
  avatarScope = 'far',
  avatarPlanState = null;

function avatarHeadAnchor(joints) {
  if (!joints || joints.length < 13) return null;
  const sx = (joints[5][0] + joints[6][0]) / 2,
    sy = (joints[5][1] + joints[6][1]) / 2,
    hx = (joints[11][0] + joints[12][0]) / 2,
    hy = (joints[11][1] + joints[12][1]) / 2;
  const torso = Math.hypot(sx - hx, sy - hy);
  if (!Number.isFinite(torso) || torso < 8) return null;
  const ux = (sx - hx) / torso,
    uy = (sy - hy) / torso,
    priorX = sx + ux * 0.42 * torso,
    priorY = sy + uy * 0.42 * torso;
  const face = [];
  for (let i = 0; i < Math.min(5, joints.length); i++) {
    const p = joints[i];
    if (!p || p.length < 3) continue;
    if (p[2] >= 0.26 && Number.isFinite(p[0]) && Number.isFinite(p[1])) face.push([p[0], p[1]]);
  }
  let cx = priorX,
    cy = priorY;
  if (face.length >= 2 || (face.length === 1 && joints[0][2] >= 0.5)) {
    const fx = face.reduce((s, p) => s + p[0], 0) / face.length,
      fy = face.reduce((s, p) => s + p[1], 0) / face.length;
    if (Math.hypot(fx - priorX, fy - priorY) <= 0.65 * torso) {
      cx = 0.65 * fx + 0.35 * priorX;
      cy = 0.65 * fy + 0.35 * priorY;
    }
  }
  return [cx, cy, Math.max(6, 0.3 * torso)];
}

function avatarSmooth(values, sigma) {
  const n = values.length;
  if (n <= 1) return values.slice();
  const radius = Math.max(1, Math.round(2 * sigma));
  const weights = [];
  for (let k = -radius; k <= radius; k++) weights.push(Math.exp(-0.5 * (k / sigma) ** 2));
  const total = weights.reduce((a, b) => a + b, 0);
  const out = new Array(n);
  for (let i = 0; i < n; i++) {
    let acc = 0;
    for (let k = -radius; k <= radius; k++) {
      const j = Math.min(n - 1, Math.max(0, i + k));
      acc += weights[k + radius] * values[j];
    }
    out[i] = acc / total;
  }
  return out;
}

function avatarPlan(poseData, scope, rate) {
  const result = new Map();
  if (!poseData || !poseData.tracks) return result;
  if (scope !== 'far' && scope !== 'all') return result;
  if (!Number.isFinite(rate) || rate <= 0) rate = 30;
  const maxGap = Math.max(1, Math.round(0.45 * rate)),
    sigma = Math.max(0.8, 0.09 * rate);
  for (const rows of poseData.tracks) {
    const entries = [],
      seen = new Set();
    for (const row of rows || []) {
      if (!row || row.length < 5) continue;
      const frame = Math.round(+row[0]),
        floorY = +row[2];
      if (!Number.isFinite(frame) || seen.has(frame)) continue;
      if (scope === 'far' && !(Number.isFinite(floorY) && floorY > 0)) continue;
      const anchor = avatarHeadAnchor(row[4]);
      if (!anchor) continue;
      seen.add(frame);
      entries.push([frame, ...anchor]);
    }
    entries.sort((a, b) => a[0] - b[0]);
    const segments = [];
    for (const entry of entries) {
      if (segments.length && entry[0] - segments.at(-1).at(-1)[0] <= maxGap) segments.at(-1).push(entry);
      else segments.push([entry]);
    }
    for (const segment of segments) {
      const frames = segment.map((e) => e[0]),
        cx = avatarSmooth(segment.map((e) => e[1]), sigma),
        cy = avatarSmooth(segment.map((e) => e[2]), sigma),
        radius = avatarSmooth(segment.map((e) => e[3]), sigma),
        push = (f, box) => {
          if (!result.has(f)) result.set(f, []);
          result.get(f).push(box);
        };
      frames.forEach((f, i) => push(f, [cx[i], cy[i], radius[i]]));
      for (let a = 0; a + 1 < frames.length; a++) {
        const f0 = frames[a],
          f1 = frames[a + 1];
        if (f1 - f0 <= 1) continue;
        for (let f = f0 + 1; f < f1; f++) {
          const t = (f - f0) / (f1 - f0);
          push(f, [
            cx[a] + (cx[a + 1] - cx[a]) * t,
            cy[a] + (cy[a + 1] - cy[a]) * t,
            radius[a] + (radius[a + 1] - radius[a]) * t,
          ]);
        }
      }
    }
  }
  return result;
}

function avatarBoxesAt(frame) {
  if (!avatarOn || !pose) return null;
  const rate = fps();
  if (
    !avatarPlanState ||
    avatarPlanState.pose !== pose ||
    avatarPlanState.scope !== avatarScope ||
    avatarPlanState.rate !== rate
  ) {
    avatarPlanState = { pose, scope: avatarScope, rate, plan: avatarPlan(pose, avatarScope, rate) };
  }
  return avatarPlanState.plan.get(frame) || null;
}

function drawAvatar(c, cx, cy, r) {
  if (!Number.isFinite(cx) || !Number.isFinite(cy) || !Number.isFinite(r) || r <= 0) return;
  const x = cx,
    y = cy,
    hair = '#3b2a22',
    skin = '#ffdbb2',
    blush = '#ff9c9c',
    ink = '#2d2323';
  c.fillStyle = '#ffffff';
  c.beginPath();
  c.arc(x, y - 0.04 * r, 1.12 * r, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = hair;
  c.beginPath();
  c.arc(x, y - 0.04 * r, r, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = skin;
  c.beginPath();
  c.ellipse(x, y + 0.1 * r, 0.82 * r, 0.86 * r, 0, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = hair;
  c.beginPath();
  c.ellipse(x, y - 0.38 * r, 0.82 * r, 0.32 * r, 0, 0, Math.PI * 2);
  c.fill();
  c.fillStyle = blush;
  for (const side of [-1, 1]) {
    c.beginPath();
    c.ellipse(x + side * 0.5 * r, y + 0.36 * r, 0.14 * r, 0.11 * r, 0, 0, Math.PI * 2);
    c.fill();
  }
  for (const side of [-1, 1]) {
    const ex = x + side * 0.3 * r,
      ey = y + 0.1 * r;
    c.fillStyle = ink;
    c.beginPath();
    c.arc(ex, ey, 0.11 * r, 0, Math.PI * 2);
    c.fill();
    if (r >= 10) {
      c.fillStyle = '#ffffff';
      c.beginPath();
      c.arc(ex - 0.03 * r, ey - 0.03 * r, 0.04 * r, 0, Math.PI * 2);
      c.fill();
    }
  }
  c.strokeStyle = ink;
  c.lineWidth = Math.max(0.6, 0.1 * r);
  c.beginPath();
  c.ellipse(x, y + 0.26 * r, 0.28 * r, 0.2 * r, 0, (15 * Math.PI) / 180, (165 * Math.PI) / 180);
  c.stroke();
}

function drawAvatars2D(c, f) {
  if (typeof mode !== 'undefined' && mode) return;
  const boxes = avatarBoxesAt(f);
  if (!boxes) return;
  c.save();
  for (const [cx, cy, r] of boxes) drawAvatar(c, cx, cy, r);
  c.restore();
}

function resetAvatar() {
  avatarOn = false;
  avatarPlanState = null;
  syncAvatarControls();
}

function syncAvatarControls() {
  const btn = $('avatarToggle'),
    sel = $('avatarScope');
  if (btn) {
    btn.disabled = !pose;
    btn.classList.toggle('on', avatarOn);
    btn.setAttribute('aria-pressed', avatarOn);
  }
  if (sel) {
    sel.disabled = !pose;
    sel.value = avatarScope;
  }
}

function initAvatar() {
  const btn = $('avatarToggle'),
    sel = $('avatarScope');
  if (btn) {
    btn.onclick = () => {
      avatarOn = !avatarOn;
      syncAvatarControls();
      dirty = true;
    };
  }
  if (sel) {
    sel.onchange = () => {
      avatarScope = sel.value === 'all' ? 'all' : 'far';
      dirty = true;
    };
  }
  syncAvatarControls();
}
