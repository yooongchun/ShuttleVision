'use strict';
// Paths are indexed by selected clip and absolute frame, not playback order.
// They come from the export planner, before any manual player identity swaps.
let followPaths = null, followRequest = 0, followProject = null;

async function syncFollow() {
  const control = $('followView'), request = ++followRequest;
  control.hidden = step() < 4 || data.doubles;
  control.disabled = !pose || !rows().every((r) => hasAnalysis(r, 'pose'));
  control.title = control.disabled ? '请先完成所有已选回合的运动员分析' : '跟随单打近场球员，横屏会按全身动作自动留白';
  if (control.hidden || control.disabled || followProject !== id) control.value = '';
  followProject = id;
  followPaths = null;
  dirty = true;
  if (!control.value) return;
  try {
    const paths = await api(`${id}/follow?view=${control.value}`);
    if (request === followRequest) followPaths = paths;
  } catch (e) {
    if (request !== followRequest) return;
    control.value = '';
    notify(e.message);
  } finally {
    dirty = true;
  }
}

function followWindow(f) {
  if (mode || !followPaths) return null;
  const path = followPaths[idx];
  if (!path) return null;
  const i = f - path.first;
  // Playback can pause on the exclusive end, or round half a frame differently.
  if (i < -1 || i > path.windows.length) return null;
  return path.windows[Math.max(0, Math.min(i, path.windows.length - 1))];
}

function bounds(crop = followWindow(frame())) {
  const [x, y, w, h] = crop || [0, 0, 1280, data.height];
  const k = Math.min(overlay.clientWidth / w, overlay.clientHeight / h);
  return [k, (overlay.clientWidth - w * k) / 2 - x * k, (overlay.clientHeight - h * k) / 2 - y * k];
}

function frameView(c, f) {
  const crop = followWindow(f), [k, x0, y0] = bounds(crop);
  c.translate(x0, y0);
  c.scale(k, k);
  if (!crop) {
    video.style.transform = video.style.clipPath = '';
    return;
  }
  const [base, left, top] = bounds(null), scale = k / base;
  const [x, y, w, h] = crop;
  video.style.transform = `translate(${x0 - left * scale}px,${y0 - top * scale}px) scale(${scale})`;
  video.style.clipPath = `inset(${top + y * base}px ${left + (1280 - x - w) * base}px ${top + (data.height - y - h) * base}px ${left + x * base}px)`;
  c.beginPath();
  c.rect(x, y, w, h);
  c.clip();
}

function initFollowExport() {
  const control = $('followView'), select = $('exportView');
  select.parentElement.hidden = control.hidden || control.disabled;
  select.innerHTML = control.innerHTML;
  select.value = control.value;
  select.onchange = () => {
    $('exportSize').textContent = exportSize(select.value);
  };
  select.onchange();
}
