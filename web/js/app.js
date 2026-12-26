'use strict';
const $ = (id) => document.getElementById(id),
  video = $('v'),
  overlay = $('overlay'),
  main = document.querySelector('main');
let data,
  id,
  idx = 0,
  pointMap,
  spaceMap,
  dirty = true,
  last = -1,
  mode = '',
  marks = [],
  undo = [],
  toastTimer,
  denoiseActive = false,
  denoiseBusy = false,
  denoiseOriginal = false;
const rows = () => replayRows,
  current = () => rows()[idx],
  active = (k) => $(k).classList.contains('on');
const clock = (t) =>
  `${String(Math.floor(t / 60)).padStart(2, '0')}:${(t % 60).toFixed(2).padStart(5, '0')}`;
// Frame numbers in a record are counted at the replay's own rate. nframes() and pace()
// convert frame counts and per-frame amounts that were tuned at 30 fps.
const fps = () => data.fps,
  nframes = (n) => Math.max(1, Math.round((n * data.fps) / 30)),
  pace = (amount) => (amount * 30) / data.fps;
const shuttleTail = () => nframes(12); // 0.4 s, independent of replay FPS
const frame = () => Math.round(video.currentTime * fps());
function notify(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($('toast').hidden = true), 4200);
}
async function api(url, body, headers = {}) {
  const res = await fetch(
    '/' + url,
    body === undefined ? {} : { method: 'POST', body, headers: { 'X-Shuttle': '1', ...headers } },
  );
  if (res.headers.get('content-type')?.includes('json')) {
    const obj = await res.json();
    if (res.ok) return obj;
    throw Error(obj.error);
  }
  throw Error('请求失败：' + res.status);
}
let busyDismissed = false;
function busy(text, num) {
  video.pause();
  const b = $('busy');
  if (!b.open && !busyDismissed) b.showModal();
  $('progressText').textContent = text;
  $('busyNote').textContent = /排队|等待|保存当前步骤|加载回放/.test(text)
    ? '后台任务会按顺序处理，通常只需片刻；也可点「后台等待」先返回页面继续操作。'
    : '本地处理，可点「后台等待」先返回页面；请勿关闭启动窗口。';
  const p = b.querySelector('progress');
  if (num === undefined) p.removeAttribute('value');
  else p.value = num;
}
function dismissBusy() {
  busyDismissed = true;
  $('busy').close();
}
$('busyWait').onclick = dismissBusy;
$('busy').oncancel = (e) => {
  e.preventDefault();
  dismissBusy();
};
async function run(task) {
  busyDismissed = false;
  try {
    await task();
  } catch (e) {
    notify(e.message);
  } finally {
    busyDismissed = false;
    $('busy').close();
  }
}
let canEnhance = false, canPose = false;
async function refreshLibrary() {
  const list = await api('api');
  $('library').replaceChildren(...list.map((q) => new Option(`${q.name} · ${stepNames[q.step]}`, q.id)));
  $('library').hidden = $('libraryLabel').hidden = !list.length;
  const hasProject = Boolean(data);
  if (document.body.dataset.view !== 'gallery') {
    $('empty').hidden = Boolean(list.length) || hasProject;
    main.hidden = !list.length && !hasProject;
  }
  $('export').disabled = !list.length && !hasProject;
  return list;
}
async function init(target) {
  const engines = await api('engines').catch(() => ({}));
  canEnhance = Boolean(engines.tracknet);
  canPose = Boolean(engines.pose);
  const list = await refreshLibrary();
  if (target) await load(target);
  else if (list.length && document.body.dataset.view !== 'gallery') await load(list[0].id);
  await refreshCollectionButton();
}
async function openProject(target) {
  const engines = await api('engines').catch(() => ({}));
  canEnhance = Boolean(engines.tracknet);
  canPose = Boolean(engines.pose);
  const list = await refreshLibrary();
  if (!list.some((q) => q.id === target)) await refreshLibrary();
  if (window.galleryUI) window.galleryUI.showWorkspace();
  else {
    document.body.dataset.view = 'workspace';
    $('galleryView').hidden = true;
    main.hidden = false;
  }
  await load(target);
  window.scrollTo(0, 0);
}
async function refreshCollectionButton() {
  try {
    const list = await api('api/collections');
    const count = list.reduce((n, c) => n + (c.items?.length || 0), 0);
    const btn = $('collections');
    if (btn) btn.textContent = count ? `合集 · ${count}` : '合集';
  } catch (e) {}
}
async function load(target) {
  busy('加载回放…');
  if (step() === 2) await flushSelection();
  video.pause();
  cancel();
  let a = await api(target + '/analysis');
  if (a.activeJob) {
    try {
      await waitJob(a.activeJob);
    } catch (e) {
      notify(e.message);
    }
    a = await api(target + '/analysis');
  }
  rawPose = a.workflow.step >= 4 ? await api(target + '/players') : null;
  replayRows = [];
  if (a.workflow.step === 1) a.workflow.step = 2;
  data = a;
  id = target;
  idx = 0;
  denoiseActive = false;
  denoiseOriginal = false;
  undo = [];
  resetAvatar();
  $('library').value = id;
  resetCourt();
  setReplaySource(false);
  syncAudioButton();
  main.hidden = false;
  $('empty').hidden = true;
  $('seek').max = data.duration;
  $('masterView').hidden = data.quality !== 'proxy';
  $('replayInfo').textContent = data.size ? `${mediaDescription()} · ${+data.fps.toFixed(3)} fps${data.rallies_engine === 'huji' ? ' · Huji 回合分类' : data.rallies_engine === 'rallycut' ? ' · RallyCut 切分' : ''} · ` : '';
  document.title = `${data.name} · ShuttleVision`;
  showStep(true);
  window.scrollTo(0, 0);
  $('busy').close();
}
function mediaDescription() {
  const preview = data.size.join('×');
  if (data.quality === 'proxy') {
    const origin = data.sourcePath ? '引用原片' : '原片';
    return `智能代理 ${preview} · ${origin}及导出 ${data.sourceSize.join('×')}`;
  }
  const label = { direct: '原片直读', original: '原分辨率转码', compact: '轻量压缩' };
  return `${label[data.quality] || '回放副本'} ${preview}`;
}
function replayMediaUrl(original = false) {
  if (denoiseActive) return `/${id}/${original ? 'source-denoised' : 'video-denoised'}.mp4`;
  return `/${id}/${original ? 'source' : 'video'}.mp4`;
}
function syncAudioButton() {
  $('audioDenoise').classList.toggle('on', denoiseActive);
  $('audioDenoise').setAttribute('aria-pressed', denoiseActive);
  $('audioDenoise').disabled = denoiseBusy || !data;
}
function setReplaySource(original, time = null) {
  denoiseOriginal = Boolean(original);
  video.pause();
  const button = $('masterView');
  button.textContent = original ? '返回代理预览' : '查看原片';
  button.setAttribute('aria-pressed', original);
  button.classList.toggle('on', original);
  video.onloadedmetadata = () => {
    if (time !== null) video.currentTime = Math.min(time, video.duration);
    else if (step() >= 3 && rows().length) goto(0);
    video.playbackRate = active('speed') ? 0.5 : 1;
    dirty = true;
  };
  video.onerror = () => {
    if (original) {
      setReplaySource(false, time);
      notify('原片缺失或浏览器无法播放此编码，已返回代理预览');
    } else notify('无法解码回放，请检查视频或改用智能代理导入');
  };
  video.src = replayMediaUrl(original);
}
async function toggleAudioDenoise() {
  if (!data || denoiseBusy) return;
  if (denoiseOriginal && data.quality !== 'proxy') {
    notify('当前项目没有保留原片，请返回代理预览后切换降噪');
    return;
  }
  const original = denoiseOriginal;
  const wasPlaying = !video.paused && !video.ended;
  const time = video.currentTime;
  const rate = video.playbackRate;
  const next = !denoiseActive;
  denoiseBusy = true;
  syncAudioButton();
  try {
    if (next) {
      busy('正在生成降噪音轨…');
      const query = `?original=${original ? '1' : '0'}`;
      const res = await fetch(`/${id}/audio-denoise${query}`, { headers: { 'X-Shuttle': '1' } });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw Error(err.error || '生成降噪音轨失败');
      }
    }
    denoiseActive = next;
    video.pause();
    const previousError = video.onerror;
    let onDenoiseError;
    onDenoiseError = () => {
      video.removeEventListener('error', onDenoiseError);
      denoiseActive = false;
      denoiseBusy = false;
      $('busy').close();
      syncAudioButton();
      video.onerror = previousError;
      video.src = replayMediaUrl(original);
      video.load();
      notify('无法加载降噪音轨，已恢复原声');
    };
    video.addEventListener('error', onDenoiseError, { once: true });
    video.onerror = null;
    video.onloadedmetadata = () => {
      video.removeEventListener('error', onDenoiseError);
      video.onerror = previousError;
      video.currentTime = Math.min(time, Math.max(0, video.duration - 0.001));
      video.playbackRate = rate;
      if (wasPlaying) video.play().catch(() => {});
      dirty = true;
    };
    video.src = replayMediaUrl(original);
    video.load();
    notify(next ? '已切换为降噪声音' : '已切换为原声音');
  } catch (e) {
    notify(e.message);
  } finally {
    denoiseBusy = false;
    $('busy').close();
    syncAudioButton();
  }
}
$('audioDenoise').onclick = () => run(toggleAudioDenoise);
$('masterView').onclick = () => setReplaySource(!active('masterView'), video.currentTime);

$('library').onchange = () => run(async () => {
  const target = $('library').value;
  $('library').value = id;
  await load(target);
});
function openImportDialog() {
  $('importDialog').showModal();
  $('importPath').focus();
}
$('importVideo').onclick = $('choose').onclick = openImportDialog;
$('importCancel').onclick = () => $('importDialog').close();
$('importChooseFile').onclick = () => {
  $('importDialog').close();
  $('file').click();
};
$('importDialog').onclick = (e) => {
  if (e.target === $('importDialog')) $('importDialog').close();
};
$('importPathGo').onclick = () => {
  const path = $('importPath').value.trim();
  if (!path) return notify('请输入原视频的完整路径');
  $('importDialog').close();
  $('importPath').value = '';
  run(async () => {
    video.pause();
    document.querySelector('#selection video')?.pause();
    busy('读取原视频并生成代理预览…');
    if (step() === 2) await flushSelection();
    const key = await api('import-path', JSON.stringify({ path }), { 'Content-Type': 'application/json' });
    await waitJob(key);
    $('importPath').value = '';
    await openProject(key);
  });
};
$('importPath').onkeydown = (e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    $('importPathGo').click();
  }
};
async function waitJob(key) {
  for (;;) {
    const s = await api(key + '/status');
    if (s.percent < 0) throw Error(s.text);
    if (s.percent === 100) break;
    busy(s.text, s.percent);
    await new Promise((r) => setTimeout(r, 900));
  }
}
$('file').onchange = () => {
  const file = $('file').files[0];
  if (!file) return;
  $('file').value = '';
  video.pause();
  document.querySelector('#selection video')?.pause();
  run(async () => {
    busy('上传视频并生成代理预览…');
    if (step() === 2) await flushSelection();
    const key = await api('upload', file, { 'X-Name': encodeURIComponent(file.name), 'X-Quality': 'proxy' });
    await waitJob(key);
    await openProject(key);
  });
};
function exportSize(view = '') {
  let size = data.quality === 'proxy' ? data.sourceSize : data.size;
  if (view && size) {
    const [w, h] = size.map((x) => x - x % 2), ratio = view === 'portrait' ? 9 / 16 : 16 / 9;
    size = [Math.min(w, h * ratio), Math.min(h, w / ratio)].map((x) => 2 * Math.round(x / 2));
  }
  return size ? `${size.join('×')} · ${+fps().toFixed(3)} fps` : `${+fps().toFixed(3)} fps`;
}
function replayLayers() {
  const layers = [];
  if (active('tail')) layers.push('ball');
  if (pose && active('bones')) layers.push('bones');
  if (pose && active('speedTag')) layers.push('cards');
  if (pose && active('heatToggle')) layers.push('retain');
  if (pose && data.floor && active('movementHeat')) layers.push('footheat');
  return { layers, player: 'all', avatar: pose && avatarOn ? avatarScope : null };
}
function setExportLayer(config, name, enabled) {
  const layers = (config.layers || []).filter((layer) => layer !== name);
  if (enabled) layers.push(name);
  config.layers = layers;
}
$('export').onclick = () => {
  video.pause();
  const config = replayLayers();
  const bonesAvailable = Boolean(pose);
  const bonesEnabled = bonesAvailable && active('bones');
  const cardsAvailable = Boolean(pose);
  const cardsEnabled = cardsAvailable && (active('speedTag') || active('bones'));
  const footHeatAvailable = Boolean(pose && data.floor);
  const footHeatEnabled = footHeatAvailable && active('movementHeat');
  const avatarAvailable = Boolean(pose);
  const avatarEnabled = avatarAvailable && avatarOn;
  const duration = rows().reduce((sum, _, i) => {
    const [start, end] = clipBounds(i);
    return sum + end - start;
  }, 0);
  $('formTitle').textContent = '导出复盘视频';
  $('fields').innerHTML = `<p><b>${rows().length} 个回合</b> · ${clock(duration)} · <span id="exportSize"></span><br />按所选视角导出，不包含 3D 窗口。</p>
    <div class="exportOptions">
      <label>导出视角<select id="exportView"></select></label>
      <label>人体骨架<input id="exportBones" type="checkbox" ${bonesEnabled ? 'checked' : ''} ${bonesAvailable ? '' : 'disabled'} /></label>
      ${bonesAvailable ? '' : '<p>尚未完成与当前标定一致的姿态分析，无法导出人体骨架。</p>'}
      <label>人物标签（名字与球速）<input id="exportCards" type="checkbox" ${cardsEnabled ? 'checked' : ''} ${cardsAvailable ? '' : 'disabled'} /></label>
      ${cardsAvailable ? '' : '<p>需先完成与当前标定一致的姿态分析，才能导出人物标签。</p>'}
      <label>移动热力图<input id="exportFootHeat" type="checkbox" ${footHeatEnabled ? 'checked' : ''} ${footHeatAvailable ? '' : 'disabled'} /></label>
      ${footHeatAvailable ? '' : '<p>需先标定球场并完成姿态分析，才能导出移动热力图。</p>'}
      <label>卡通头像打码<input id="exportAvatar" type="checkbox" ${avatarEnabled ? 'checked' : ''} ${avatarAvailable ? '' : 'disabled'} /></label>
      <label>打码范围<select id="exportAvatarScope" ${avatarAvailable ? '' : 'disabled'}>
        <option value="far" ${avatarScope === 'far' ? 'selected' : ''}>仅远端球员</option>
        <option value="all" ${avatarScope === 'all' ? 'selected' : ''}>全部已追踪球员</option>
      </select></label>
      ${avatarAvailable ? '' : '<p>需先完成与当前标定一致的姿态分析，才能导出卡通头像打码。</p>'}
      <label>音频降噪<input id="exportDenoise" type="checkbox" ${denoiseActive ? 'checked' : ''} /></label>
    </div>`;
  initFollowExport();
  $('applyForm').textContent = '确认导出';
  $('form').returnValue = '';
  $('form').onclose = () => {
    if ($('form').returnValue !== 'apply') return;
    setExportLayer(config, 'bones', bonesAvailable && Boolean($('exportBones')?.checked));
    setExportLayer(config, 'footheat', footHeatAvailable && Boolean($('exportFootHeat')?.checked));
    setExportLayer(config, 'cards', cardsAvailable && Boolean($('exportCards')?.checked));
    config.denoise = Boolean($('exportDenoise')?.checked);
    if ($('exportView').value) config.follow = $('exportView').value;
    const avatarScopeValue = $('exportAvatarScope')?.value === 'all' ? 'all' : 'far';
    config.avatar = avatarAvailable && $('exportAvatar')?.checked ? avatarScopeValue : null;
    run(async () => {
      busy(config.denoise ? '正在导出复盘视频 · 音频降噪…' : '正在导出复盘视频…');
      await api(id + '/render', JSON.stringify(config), { 'X-Selected': '1' });
      location.href = `/${id}/highlight.mp4`;
    });
  };
  $('form').showModal();
};
function patch() {
  const { doubles, corners, rallies } = data;
  return structuredClone({
    doubles,
    corners,
    rallies,
    reference: data.reference || 0,
    compensate: !!data.camera?.length,
  });
}
async function update(fn, back = false) {
  const prev = patch(),
    temp = patch();
  if (!back) fn(temp, temp.rallies.find((r) => r.uid === current().uid));
  await run(async () => {
    busy('更新复盘数据…');
    const out = await api(id + '/edit', JSON.stringify(back ? undo.at(-1) : temp));
    if (back) undo.pop();
    else {
      undo.push(prev);
      if (undo.length > 15) undo.shift();
    }
    data = out;
    showStep();
    const [start, end] = clipBounds(idx);
    if (video.currentTime < start || video.currentTime > end) goto(idx);
  });
}
// A flight discontinuity is not automatically a hit: require local velocity
// reversal or a nearby impulse for a clipped track. Never count sound alone.
function hits() {
  if (pose && swingList.length)
    return swingList
      .map((e) => e[0])
      .filter((f) => f >= current().start * fps() && f <= current().end * fps());
  const out = [],
    p = data.points,
    around = nframes(2);
  for (let i = around; i < p.length - around; i++) {
    const [f, x, y, id] = p[i],
      [g, u, v, n] = p[i + 1];
    if (
      id === n ||
      f / fps() < current().start ||
      g / fps() > current().end ||
      g - f > nframes(7) ||
      p[i - around][3] !== id ||
      p[i + around][3] !== n
    )
      continue;
    const dx = x - p[i - around][1],
      dy = y - p[i - around][2],
      du = p[i + around][1] - u,
      dv = p[i + around][2] - v;
    const cos = (dx * du + dy * dv) / Math.max(1, Math.hypot(dx, dy) * Math.hypot(du, dv));
    const contact = Math.round((g + f) / 2),
      sound = data.audio.some((t) => Math.abs(t * fps() - contact) < nframes(6));
    if (
      (cos < 0.23 || (sound && cos < 0.8)) &&
      Math.hypot(x - u, y - v) < pace(110) * (g - f) &&
      contact - (out.at(-1) ?? -100) > nframes(7)
    )
      out.push(contact);
  }
  return out;
}
function jumpHit(step) {
  const at = frame(),
    next = step < 0 ? hits().findLast((f) => f < at) : hits().find((f) => f > at);
  if (next === undefined) return notify('本回合该方向没有更多候选击球点');
  video.pause();
  video.currentTime = next / fps();
  notify(`疑似击球 · ${clock(next / fps())}，可用方向键逐帧复核`);
}
$('hitPrev').onclick = () => jumpHit(-1);
$('hitNext').onclick = () => jumpHit(1);
$('followView').onchange = syncFollow;
function refresh() {
  syncPose();
  syncFollow();
  syncAvatarControls();
  flowControls();
  pointMap = new Map(data.points.map((p) => [p[0], p]));
  spaceMap = new Map(data.xyz.map((p) => [p[0], p.slice(1)]));
  $('restore').disabled = !undo.length;
  $('count').textContent = `${rows().length} 段`;
  $('rows').replaceChildren();
  $('bands').replaceChildren();
  const final = step() === 5;
  $('col3').textContent = final ? '击球次数（估算）' : '球路';
  $('col4').textContent = final ? '跑动距离' : '姿态';
  rows().forEach((r, i) => {
    const tr = document.createElement('tr');
    tr.className = 'rallyRow';
    const ball = hasAnalysis(r, 'tracknet') ? '已识别' : hasAnalysis(r, 'opencv') ? '快速识别' : '待分析';
    const ballReady = hasAnalysis(r, 'tracknet') || hasAnalysis(r, 'opencv');
    const poseReady = hasAnalysis(r, 'pose');
    for (const txt of [String(originalNumber(r)).padStart(2, '0'), `${(r.end - r.start).toFixed(1)} 秒`,
        final ? '—' : ball, final ? '—' : poseReady ? '已识别' : '待分析']) {
      tr.insertCell().textContent = txt;
    }
    tr.cells[0].className = 'rallyIndex';
    tr.cells[2].className = final ? '' : ballReady ? 'statusText done' : 'statusText todo';
    tr.cells[3].className = final ? '' : poseReady ? 'statusText done' : 'statusText todo';
    tr.tabIndex = 0;
    tr.setAttribute('aria-label', `回合 ${originalNumber(r)}，点击定位`);
    tr.onclick = () => goto(i);
    tr.onkeydown = (e) => {
      if (e.key === 'Enter') goto(i);
    };
    $('rows').append(tr);
    const b = document.createElement('span');
    b.style.left = (r.start / data.duration) * 100 + '%';
    b.style.width = ((r.end - r.start) / data.duration) * 100 + '%';
    $('bands').append(b);
  });
  if (final) heatmap();
  select(idx);
  if (step() >= 4) loadInsights();
  else {
    requestId++;
    launches = [];
  }
  dirty = true;
}
function heatmap() {
  const bins = Array.from({ length: 18 }, () => []);
  rows().forEach((r, i) => {
    if (!r.verified || !r.zone) return;
    const [x, y] = r.zone;
    if (Math.abs(x) > 3.05 || Math.abs(y) > 6.7) return;
    const col = Math.min(5, Math.floor(((y + 6.7) / 13.4) * 6)),
      row = Math.min(2, Math.floor(((x + 3.05) / 6.1) * 3));
    bins[row * 6 + col].push(i);
  });
  const max = Math.max(...bins.map((b) => b.length), 1);
  $('zones').hidden = !bins.some((bin) => bin.length);
  $('zones').innerHTML =
    '<h3>已确认落点 · 全部已选回合</h3><div class="zoneEnds"><span>A 近场</span><span>B 远场</span></div><div class="courtGrid"></div>';
  bins.forEach((bin, i) => {
    const btn = document.createElement('button');
    btn.disabled = !bin.length;
    btn.textContent = bin.length || '·';
    btn.style.background = `rgb(30 125 161 / ${0.08 + (bin.length / max) * 0.87})`;
    btn.title = `${i % 6 < 3 ? 'A' : 'B'} 场 · ${['左', '中', '右'][Math.floor(i / 6)]}${['后', '中', '前', '前', '中', '后'][i % 6]}区 · ${bin.length} 次`;
    btn.onclick = () => {
      const n = bin.find((k) => k > idx) ?? bin[0];
      goto(n);
      toEnd();
      $('stage').scrollIntoView({ block: 'center' });
    };
    $('zones').querySelector('.courtGrid').append(btn);
  });
}
function select(i) {
  idx = i;
  dirty = true;
  const r = current();
  for (let k of ['rows', 'bands'])
    Array.from($(k).children).forEach((el, n) => el.classList.toggle('active', n === i));
  $('label').textContent = `回合 #${originalNumber(r)}`;
  $('clearLand').disabled = !r.land;
  $('calibrate').textContent = data.corners ? '重新标定' : '标定球场';
  $('currentClip').textContent = `#${originalNumber(r)} · ${(r.end - r.start).toFixed(1)} 秒`;
}
function goto(i) {
  cancel();
  select(Math.max(0, Math.min(rows().length - 1, i)));
  video.currentTime = clipBounds(idx)[0];
}
function seek(t) {
  t = Math.max(0, Math.min(data.duration, t));
  let k = rows().findLastIndex((r, i) => clipBounds(i)[0] <= t);
  select(Math.max(0, k));
  video.currentTime = t;
}
function toEnd() {
  video.pause();
  video.currentTime = current().land
    ? current().land[0] / fps()
    : Math.max(current().start, current().end - 1 / fps());
}
$('end').onclick = toEnd;
$('seek').oninput = () => seek(+$('seek').value);
$('prev').onclick = () => goto(idx - 1);
$('next').onclick = () => goto(idx + 1);
function toggle() {
  if (mode) return;
  if (!video.paused) return video.pause();
  if (
    video.ended ||
    (video.currentTime >= clipBounds(idx)[1] - 0.01 && idx === rows().length - 1)
  )
    goto(0);
  video.play().catch((e) => notify(e.message));
}
$('play').onclick = toggle;
video.onplay = () => {
  $('play').textContent = 'Ⅱ';
  $('play').setAttribute('aria-label', '暂停');
};
video.onpause = () => {
  $('play').textContent = '▶';
  $('play').setAttribute('aria-label', '播放');
};
for (let k of ['speed', 'loop', 'tail', 'speedTag'])
  $(k).onclick = () => {
    $(k).setAttribute('aria-pressed', $(k).classList.toggle('on'));
    if (k === 'speed') video.playbackRate = active(k) ? 0.5 : 1;
    dirty = true;
  };
$('full').onclick = () => toggleFullscreen(document.querySelector('.maincard'));
async function toggleFullscreen(card) {
  try {
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      await (document.exitFullscreen || document.webkitExitFullscreen).call(document);
    } else {
      await (card.requestFullscreen || card.webkitRequestFullscreen).call(card);
    }
  } catch {
    notify('浏览器未允许全屏，可直接使用窗口播放');
  }
}
function render() {
  requestAnimationFrame(render);
  if (!data || step() < 3 || !rows().length) return;
  const t = video.currentTime,
    f = frame();
  if (last === f && !dirty) return;
  last = f;
  dirty = false;
  if (!video.paused && !video.seeking) {
    const [start, end] = clipBounds(idx);
    if (t >= end - 0.009) {
      if (active('loop')) return goto(idx);
      if (idx + 1 < rows().length) return goto(idx + 1);
      video.pause();
      video.currentTime = end;
    } else if (t < start - 0.001) return goto(idx);
  }
  const r = current();
  $('time').textContent = `${clock(t)} / ${clock(data.duration)}`;
  $('seek').value = t;
  const [clipStart, clipEnd] = clipBounds(idx);
  $('badge').textContent = t < clipStart - 0.001 || t > clipEnd + 0.001
    ? '间歇'
    : `回合 #${originalNumber(r)} · 已选 ${idx + 1}/${rows().length}`;
  draw(f, r);
  scene(f, r);
}
function draw(f, r) {
  const [c] = sizeCanvas(overlay);
  c.save();
  frameView(c, f);
  c.lineCap = 'round';
  const pt = (x, y, radius, color, width = 2.6) => {
    c.strokeStyle = color;
    c.lineWidth = width;
    c.beginPath();
    c.arc(x, y, radius, 0, 7);
    c.stroke();
  };
  drawPaths2D(c, f, r);
  drawPlayers2D(c, f);
  drawAvatars2D(c, f);
  if (active('tail')) {
    let prev = null;
    const tail = shuttleTail();
    for (let i = Math.max(Math.ceil(r.start * fps()), f - tail); i <= f; i++) {
      const a = pointMap.get(i);
      if (!a) continue;
      const [, x, y, n] = a;
      const alpha = 1 - (f - i) / (tail + 1);
      c.globalAlpha = alpha ** 1.4;
      if (prev && i - prev[0] <= nframes(3) && n === prev[3]) {
        c.beginPath();
        c.moveTo(prev[1], prev[2]);
        c.lineTo(x, y);
        c.setLineDash(i - prev[0] > 1 ? [4, 5] : []);
        // Thin core with a hairline dark edge so it stays legible on bright floors.
        const core = 0.9 + alpha * 1.5;
        c.strokeStyle = '#18211880';
        c.lineWidth = core + 1.3;
        c.stroke();
        c.strokeStyle = '#ddff65';
        c.lineWidth = core;
        c.stroke();
        c.setLineDash([]);
      }
      if (i === f) {
        pt(x, y, 9.5, '#142223', 3.2);
        pt(x, y, 9.5, '#edff76', 1.6);
      }
      prev = a;
    }
    c.globalAlpha = 1;
  }
  drawCards(c, f, r);
  if (active('tail') && r.land && f >= r.land[0] && f <= r.end * fps() + 1) {
    const [at, x, y] = r.land;
    c.setLineDash(r.verified ? [] : [6, 5]);
    pt(x, y, 18, 'white');
    pt(x, y, 20 + ((f - at) % nframes(23)), '#ddff65');
    c.setLineDash([]);
    c.fillStyle = '#0c1425de';
    c.fillRect(x - 44, y - 56, 88, 25);
    c.fillStyle = 'white';
    c.font = '16px Microsoft YaHei';
    c.textAlign = 'center';
    c.fillText(r.verified ? '确认落点' : '候选落点', x, y - 37);
  }
  if (mode === 'court') {
    c.beginPath();
    marks.forEach(([x, y]) => c.lineTo(x, y));
    if (marks.length === 4) c.closePath();
    c.strokeStyle = '#dbff80';
    c.stroke();
    marks.forEach(([x, y], i) => {
      pt(x, y, 7, '#dbff80');
      c.font = 'bold 18px Segoe UI';
      c.textAlign = 'center';
      const tx = x > 1240 ? x - 20 : x + 20, ty = y < 30 ? y + 20 : y - 14;
      c.fillStyle = '#14220d';
      c.fillRect(tx - 11, ty - 12, 22, 24);
      c.fillStyle = '#dbff80';
      c.fillText(String(i + 1), tx, ty + 6);
    });
  }
  c.restore();
}
function cancel() {
  mode = '';
  marks = [];
  $('undoPoint').hidden = $('serviceMark').hidden = $('hint').hidden = $('cancelMark').hidden = true;
  $('stage').classList.remove('editing');
  dirty = true;
}
$('cancelMark').onclick = cancel;
function mark(key) {
  video.pause();
  cancel();
  mode = key;
  $('stage').classList.add('editing');
  document.querySelector('.maincard').scrollIntoView({ block: 'nearest' });
  $('hint').hidden = $('cancelMark').hidden = false;
  hint();
}
let useService = false;
// Convert the visible inner rectangle into equivalent outer corners. Perspective
// interpolation is essential here: linear extrapolation gives wrong floor positions.
function extendService(points) {
  const [[x0, y0], [x1, y1], [x2, y2], [x3, y3]] = points;
  const ax = x1 - x2,
    bx = x3 - x2,
    ay = y1 - y2,
    by = y3 - y2;
  const dx = x0 - x1 + x2 - x3,
    dy = y0 - y1 + y2 - y3,
    det = ax * by - bx * ay;
  if (!Number.isFinite(det) || Math.abs(det) < 1) throw Error('无法外推底线，请按顺序重新标定');
  const g = (dx * by - bx * dy) / det,
    h = (ax * dy - dx * ay) / det;
  function transform(u, v) {
    const d = 1 + g * u + h * v;
    if (!Number.isFinite(d) || d < 0.01) throw Error('无法外推底线，请按顺序重新标定');
    return [
      (x0 + (x1 - x0 + g * x1) * u + (x3 - x0 + h * x3) * v) / d,
      (y0 + (y1 - y0 + g * y1) * u + (y3 - y0 + h * y3) * v) / d,
    ];
  }
  const t = (6.7 - 1.98) / 3.96;
  const corners = [transform(0, -t), transform(1, -t), transform(1, 1 + t), transform(0, 1 + t)];
  if (corners.some((p) => !p.every((c) => Number.isFinite(c) && Math.abs(c) < 5000)))
    throw Error('前发球线外推失败，请检查四个点的顺序或改用双打外线重新标定');
  const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]);
  const signs = corners.map((p, i) => Math.sign(cross(p, corners[(i + 1) % 4], corners[(i + 2) % 4])));
  if (signs.some((s) => s === 0) || new Set(signs).size !== 1)
    throw Error('外推底线交叉或重合，请按远左、远右、近右、近左的顺序重新标定');
  return corners;
}
function hint() {
  $('undoPoint').hidden = mode !== 'court' || !marks.length;
  $('serviceMark').hidden = mode !== 'court' || useService;
  $('hint').textContent =
    mode === 'court'
      ? `${useService ? '前发球线与双打边线交点' : '双打外线'}：点击${['远左', '远右', '近右', '近左'][marks.length]}（${marks.length + 1}/4） · Esc 取消`
      : '点击球触地的位置 · Esc 取消';
}
$('calibrate').onclick = () => {
  useService = false;
  mark('court');
};
$('serviceMark').onclick = () => {
  useService = true;
  mark('court');
};
$('undoPoint').onclick = () => {
  marks.pop();
  hint();
  dirty = true;
};
$('setLand').onclick = () => {
  if (video.currentTime < current().start || video.currentTime > current().end)
    return notify('请先定位到当前回合内');
  mark('land');
};
overlay.onclick = (e) => {
  const [k, x, y] = bounds(),
    p = [(e.offsetX - x) / k, (e.offsetY - y) / k];
  if (!mode) {
    if (step() === 4 && video.paused && pose) {
      const player = playerAt(frame(), p);
      if (player !== null) return editIdentities(player);
    }
    return toggle();
  }
  if (p[0] < 0 || p[1] < 0 || p[0] > 1280 || p[1] > data.height) return;
  if (mode === 'court') {
    marks.push(p);
    dirty = true;
    if (marks.length < 4) return hint();
    let corners = marks;
    cancel();
    if (useService) {
      try {
        corners = extendService(corners);
      } catch (e) {
        return notify(e.message);
      }
    }
    update((t) => Object.assign(t, { corners, reference: frame(), compensate: false }));
  } else {
    cancel();
    update((t, r) => {
      r.manualLand = true;
      r.land = [frame(), ...p];
      r.verified = true;
    });
  }
};
$('clearLand').onclick = () =>
  update((t, r) => {
    r.manualLand = true;
    r.land = null;
    r.verified = false;
  });
$('restore').onclick = () => update(null, true);
document.onkeydown = (e) => {
  if (step() === 2 && !document.querySelector('dialog[open]')) return selectionUI.key(e);
  if (step() < 3) return;
  if (e.key === ' ' && e.target.matches('button:focus-visible, summary')) return;
  if (
    !data ||
    document.querySelector('dialog[open]') ||
    e.target.matches('select,input:not([type=range])')
  )
    return;
  const key = e.key.toLowerCase();
  if (key === 'escape') return cancel();
  if (mode) return;
  if (['arrowleft', 'arrowright'].includes(key)) {
    video.pause();
    seek((frame() + (key === 'arrowleft' ? -1 : 1)) / fps());
  } else {
    const target = {
      ' ': 'play',
      arrowup: 'prev',
      arrowdown: 'next',
      a: 'hitPrev',
      d: 'hitNext',
      t: 'tail',
      v: 'speedTag',
      r: 'loop',
    }[key];
    if (!target) return;
    $(target).click();
  }
  e.preventDefault();
};
new ResizeObserver(() => (dirty = true)).observe(overlay);
new ResizeObserver(() => (dirty = true)).observe(arena);
initPlayers();
initAvatar();
initFootHeat();
initFlow();
window.app = {
  openProject,
  refreshLibrary,
  hasProject: () => Boolean(data),
};
if (window.galleryUI) {
  run(async () => {
    await init();
    window.galleryUI.start();
  });
} else {
  run(() => init());
}
render();
