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
  showTail = true;
const rows = () => data.rallies,
  current = () => rows()[idx],
  active = (k) => $(k).classList.contains('on');
const clock = (t) =>
  `${String(Math.floor(t / 60)).padStart(2, '0')}:${(t % 60).toFixed(2).padStart(5, '0')}`;
// Frame numbers in a record are counted at the replay's own rate. nframes() and pace()
// convert frame counts and per-frame amounts that were tuned at 30 fps.
const fps = () => data.fps,
  nframes = (n) => Math.max(1, Math.round((n * data.fps) / 30)),
  pace = (amount) => (amount * 30) / data.fps;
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
function busy(text, num) {
  video.pause();
  const b = $('busy');
  if (!b.open) b.showModal();
  $('progressText').textContent = text;
  const p = b.querySelector('progress');
  if (num === undefined) p.removeAttribute('value');
  else p.value = num;
}
$('busy').oncancel = (e) => e.preventDefault();
async function run(task) {
  try {
    await task();
  } catch (e) {
    notify(e.message);
  } finally {
    $('busy').close();
  }
}
let canEnhance = false,
  canPose = false,
  baselineMap,
  sourceMap,
  compare = false;
async function init(target) {
  const engines = await api('engines').catch(() => ({}));
  canEnhance = Boolean(engines.tracknet);
  canPose = Boolean(engines.pose);
  const list = await api('api');
  $('library').replaceChildren(...list.map((q) => new Option(q.name, q.id)));
  $('empty').hidden = !!list.length;
  main.hidden = !list.length;
  $('export').disabled = !list.length;
  if (list.length) await load(target || list[0].id);
}
async function load(target) {
  video.pause();
  cancel();
  const [a, observations] = await Promise.all([api(target + '/analysis'), api(target + '/players')]);
  rawPose = observations;
  data = a;
  id = target;
  idx = 0;
  undo = [];
  $('library').value = id;
  video.src = `/${id}/video.mp4`;
  video.onloadedmetadata = () => {
    goto(0);
    dirty = true;
  };
  $('seek').max = data.duration;
  // The replay keeps the resolution and frame rate chosen at import.
  $('replayInfo').textContent = data.size
    ? `${data.quality === 'original' ? '原画质' : '压缩画质'}回放副本 ${data.size.join('×')} · ${+data.fps.toFixed(2)} fps · `
    : '';
  refresh();
  if (!data.corners) notify('点「标定球场」后可进行三维估算和落点投影');
}
$('library').onchange = () => run(() => load($('library').value));
$('open').onclick = $('choose').onclick = () => $('file').click();
async function waitJob(key) {
  for (;;) {
    const s = await api(key + '/status');
    if (s.percent < 0) throw Error(s.text);
    if (s.percent === 100) break;
    busy(s.text, s.percent);
    await new Promise((r) => setTimeout(r, 900));
  }
  await init(key);
}
$('file').onchange = () => {
  const file = $('file').files[0];
  if (!file) return;
  $('file').value = '';
  video.pause();
  function upload(engine, quality) {
    run(async () => {
      busy('导入本地视频…');
      await waitJob(
        await api('upload', file, {
          'X-Name': encodeURIComponent(file.name),
          'X-Engine': engine,
          'X-Quality': quality,
        }),
      );
    });
  }
  $('formTitle').textContent = '选择导入方式';
  $('fields').innerHTML =
    (canEnhance
      ? '<select id="engine"><option value="tracknet">TrackNetV3 + OpenCV · 精细</option><option value="opencv">OpenCV · 快速</option></select>'
      : '') +
    '<select id="quality"><option value="original">原画质 · 保留原分辨率和帧率</option><option value="compact">压缩画质 · 缩到 1280×720</option></select><p>原画质文件大，处理和导出都更慢；压缩画质文件小、处理快。导入后不能更改。' +
    (canEnhance ? '精细模式优先使用本机加速设备，耗时取决于设备性能。可先快速分析，再单独生成增强副本。' : '') +
    '</p>';
  $('form').returnValue = '';
  $('form').onclose = () => {
    if ($('form').returnValue === 'apply')
      upload(canEnhance ? $('engine').value : 'opencv', $('quality').value);
  };
  $('form').showModal();
};
$('enhance').onclick = () => {
  video.pause();
  if (
    confirm(
      '另存 TrackNet 增强副本，保留当前比分、回合区间和落点。分析期间请保持本地服务运行。现在开始？',
    )
  )
    run(async () => {
      busy('生成增强副本…');
      await waitJob(await api(id + '/enhance', ''));
    });
};
function trackerUI() {
  const t = data.tracking;
  $('engineTitle').textContent = t ? 'TrackNetV3 + OpenCV' : 'OpenCV 快速';
  $('compare').hidden = !t;
  $('enhance').hidden = !!t || !canEnhance;
  $('trackingNote').textContent = t
    ? `${t.backend || 'OpenCV CPU'} · 候选帧 ${t.baseFrames} → ${data.points.length}　·　模型推理 ${Math.round(t.seconds)} 秒`
    : canEnhance
      ? '本地分析 · 增强副本不改原记录'
      : '未安装 TrackNet 模型 · 可用 OpenCV 快速分析';
  baselineMap = new Map((data.baseline || []).map((p) => [p[0], p]));
  sourceMap = new Map((t?.sources || []).map((p) => [p[0], p]));
  compare = false;
  switchTrack();
}
function switchTrack() {
  $('compare').textContent = compare ? '返回融合轨迹' : '对比原轨迹';
  $('compare').classList.toggle('on', compare);
  dirty = true;
}
$('compare').onclick = () => {
  compare = !compare;
  switchTrack();
};
$('export').onclick = () => {
  video.pause();
  $('formTitle').textContent = '导出所选回合';
  $('fields').innerHTML =
    '<select id="exportKind"><option value="render">轨迹版 · 比分、拖尾、初速、落点</option><option value="export">纯对抗 · 无叠加</option></select><p>保留原声。轨迹版使用该记录的分析轨迹，不受对比开关影响。* 表示比分有未决或估分，LAND? 表示候选落点。</p>';
  $('form').returnValue = '';
  $('form').onclose = () => {
    if ($('form').returnValue !== 'apply') return;
    const op = $('exportKind').value;
    run(async () => {
      busy('正在编码对抗视频…');
      await api(id + '/' + op, '');
      location.href = `/${id}/${op === 'render' ? 'highlight' : 'rallies'}.mp4`;
    });
  };
  $('form').showModal();
};
$('json').onclick = () => {
  const a = document.createElement('a');
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(pose ? { ...data, players: pose } : data)], { type: 'application/json' }),
  );
  a.download = 'shuttlevision.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
};
function patch() {
  const { initial, doubles, corners, rallies } = data;
  return structuredClone({
    initial,
    doubles,
    corners,
    rallies,
    target: data.target || 0,
    reference: data.reference || 0,
    compensate: !!data.camera?.length,
  });
}
async function update(fn, back = false) {
  const prev = patch(),
    temp = patch();
  if (!back) fn(temp, temp.rallies[idx]);
  await run(async () => {
    busy('更新复盘数据…');
    const out = await api(id + '/edit', JSON.stringify(back ? undo.at(-1) : temp));
    if (back) undo.pop();
    else {
      undo.push(prev);
      if (undo.length > 15) undo.shift();
    }
    data = out;
    idx = Math.min(idx, rows().length - 1);
    refresh();
    if (video.currentTime < current().start || video.currentTime > current().end) goto(idx);
  });
}
const winner = (r) => r.winner || r.suggestion || '?';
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
function score(n, before = false) {
  const entry = before ? data.timeline?.[n]?.before : data.timeline?.[n - 1]?.after;
  const state = entry || {
    a: data.initial[0],
    b: data.initial[1],
    games: [0, 0],
    unknown: 0,
    estimated: 0,
  };
  return { ...state, est: state.estimated, mark: state.unknown ? ' *' : state.estimated ? ' ≈' : '' };
}
function refresh() {
  trackerUI();
  syncPose();
  pointMap = new Map(data.points.map((p) => [p[0], p]));
  spaceMap = new Map(data.xyz.map((p) => [p[0], p.slice(1)]));
  $('restore').disabled = !undo.length;
  const all = rows(),
    total = all.reduce((a, r) => a + r.end - r.start, 0),
    s = score(all.length);
  $('count').textContent = `${all.length} 段 · ${s.unknown} 待定 · ${s.est} 自动判分`;
  $('rows').replaceChildren();
  $('bands').replaceChildren();
  let j = 0;
  all.forEach((r, i) => {
    const tr = document.createElement('tr'),
      w = winner(r),
      s = score(i + 1);
    while (j < data.points.length && data.points[j][0] / fps() < r.start) j++;
    const k = j;
    while (j < data.points.length && data.points[j][0] / fps() < r.end) j++;
    for (const txt of [
      String(i + 1).padStart(2, '0'),
      `${clock(r.start)} – ${clock(r.end)}`,
      `${(r.end - r.start).toFixed(1)} s`,
      j - k,
      data.timeline?.[i]?.finished
        ? '比赛已结束'
        : w === '?'
          ? '待确认'
          : w === '-'
            ? '不计分'
            : (data.target ? '队' + data.timeline[i].team : w) + (r.winner ? '' : ' · 自动'),
      `${data.target ? s.games.join('–') + ' 局 · ' : ''}${s.a} : ${s.b}${s.mark}`,
    ]) {
      const td = document.createElement('td');
      td.textContent = txt;
      tr.append(td);
    }
    tr.tabIndex = 0;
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
  $('metrics').innerHTML =
    [
      ['已选回合时长', total.toFixed(1) + ' s'],
      ['平均回合时长', (total / all.length).toFixed(1) + ' s'],
      ['最长回合', Math.max(...all.map((r) => r.end - r.start)).toFixed(1) + ' s'],
      ['累计比分', `${data.target ? s.games.join('–') + ' 局 · ' : ''}${s.a} : ${s.b}${s.mark}`],
    ]
      .map(([k, v]) => `<div><small>${k}</small><b>${v}</b></div>`)
      .join('') +
    `<p>原片 ${clock(data.duration)}　·　球影候选 ${data.points.length} 帧　·　拟合 ${data.xyz.length} 帧<br>* 含未决回合　≈ 含自动判分　·　时长含剪辑余量</p>`;
  heatmap();
  select(idx);
  loadInsights();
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
  $('zones').innerHTML =
    '<p>A 近场　　　　　　　│　B 远场</p><div class="courtGrid"></div><p>仅计已确认的场内落点。点击有数字的分区循环回看。</p>';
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
    };
    $('zones').querySelector('div').append(btn);
  });
}
for (const key of ['heat', 'stats'])
  $(key).onclick = () => {
    for (const k of ['heat', 'stats']) $(k).classList.toggle('on', k === key);
    $('zones').hidden = key !== 'heat';
    $('metrics').hidden = key === 'heat';
  };
function select(i) {
  idx = i;
  dirty = true;
  const r = current();
  for (let k of ['rows', 'bands'])
    Array.from($(k).children).forEach((el, n) => el.classList.toggle('active', n === i));
  $('label').textContent = `回合 ${i + 1} · 判读`;
  const auto = r.suggestion
    ? `自动推断 ${r.suggestion} 得分${r.confidence === 'high' ? '' : '（把握较低）'}：${r.basis}`
    : '';
  $('reason').textContent = r.fallback
    ? '追踪证据不足，保留原片，可手动拆分。'
    : !data.corners
      ? '请先标定球场，才能自动推断得分；也可以直接指定得分方。'
      : r.winner
        ? `已人工指定，以人工为准。${auto ? auto + '。' : r.basis ? r.basis + '。' : ''}再点一次同一按钮恢复自动。`
        : auto
          ? `${auto}。已直接计分，点下方按钮可改。`
          : `未能自动判分：${r.basis || '没有可用的落点或球路末端'}。请直接指定得分方。`;
  $('merge').disabled = i === rows().length - 1;
  $('clearLand').disabled = !r.land;
  $('calibrate').textContent = data.corners ? '重新标定' : '标定球场';
  document.querySelectorAll('[data-w]').forEach((b) => {
    b.classList.toggle('on', b.dataset.w === r.winner);
    b.classList.toggle('auto', !r.winner && b.dataset.w === r.suggestion);
  });
}
function goto(i) {
  cancel();
  select(Math.max(0, Math.min(rows().length - 1, i)));
  video.currentTime = current().start;
}
function seek(t) {
  t = Math.max(0, Math.min(data.duration, t));
  let k = rows().findLastIndex((r) => r.start <= t);
  select(Math.max(0, k));
  video.currentTime = t;
}
function toEnd() {
  video.pause();
  video.currentTime = current().land
    ? current().land[0] / fps()
    : Math.max(current().start, current().end - 1);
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
    (video.currentTime >= current().end - 0.01 && active('only') && idx === rows().length - 1)
  )
    goto(0);
  video.play().catch((e) => notify(e.message));
}
$('play').onclick = toggle;
video.onplay = () => ($('play').textContent = 'Ⅱ');
video.onpause = () => ($('play').textContent = '▶');
video.onerror = () => notify('无法解码回放，请检查浏览器是否支持 H.264/AAC 格式的 MP4');
$('speed').onchange = (e) => (video.playbackRate = +e.target.value);
for (let k of ['only', 'loop', 'tail', 'speedTag'])
  $(k).onclick = () => {
    $(k).classList.toggle('on');
    dirty = true;
  };
$('full').onclick = async () => {
  const card = document.querySelector('.maincard');
  try {
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      await (document.exitFullscreen || document.webkitExitFullscreen).call(document);
    } else {
      await (card.requestFullscreen || card.webkitRequestFullscreen).call(card);
    }
  } catch {
    notify('浏览器未允许全屏，可直接使用窗口播放');
  }
};
function render() {
  requestAnimationFrame(render);
  if (!data) return;
  const t = video.currentTime,
    f = frame();
  if (last === f && !dirty) return;
  last = f;
  dirty = false;
  if (!video.paused && !video.seeking) {
    if (t >= current().end - 0.009) {
      if (active('loop')) return goto(idx);
      if (active('only')) {
        if (idx + 1 < rows().length) return goto(idx + 1);
        video.pause();
        video.currentTime = current().end;
      } else if (idx + 1 < rows().length && t >= rows()[idx + 1].start) select(idx + 1);
    } else if (t < current().start && active('only')) return goto(idx);
  }
  const r = current(),
    s = t >= (r.land ? r.land[0] / fps() : r.end - 0.04) ? score(idx + 1) : score(idx, true);
  const two = (n) => String(n).padStart(2, '0');
  $('a').textContent = two(s.swapped ? s.b : s.a);
  $('b').textContent = two(s.swapped ? s.a : s.b);
  $('flag').textContent = s.unknown
    ? `待定 ${s.unknown} · 自动 ${s.est}`
    : s.est
      ? '含自动判分'
      : '片段累计';
  if (data.target)
    $('flag').textContent =
      `局 ${s.games.join(':')} · 近场为队${s.swapped ? 'B' : 'A'}${s.mark} ${s.server ? '发球 ' + s.server : ''}`;
  $('time').textContent = `${clock(t)} / ${clock(data.duration)}`;
  $('seek').value = t;
  $('badge').textContent =
    t < r.start || t > r.end ? '间歇' : `回合 ${String(idx + 1).padStart(2, '0')} / ${rows().length}`;
  const src = sourceMap.get(f);
  $('source').textContent = compare
    ? '主画面：原始 OpenCV · 3D 仍为融合结果'
    : !data.tracking
      ? ''
      : !src
        ? '当前帧无球影'
        : { agreement: '双路吻合', model: '模型定位', motion: '仅运动检测' }[src[1]] +
          (src[2] === null ? '' : ` · 热图峰值 ${src[2].toFixed(2)}`);
  showMotion(f);
  draw(f, r);
  scene(f, r);
}
function bounds() {
  const k = Math.min(overlay.clientWidth / 1280, overlay.clientHeight / data.height);
  return [k, (overlay.clientWidth - 1280 * k) / 2, (overlay.clientHeight - data.height * k) / 2];
}
function draw(f, r) {
  const [c] = sizeCanvas(overlay),
    [k, x0, y0] = bounds();
  c.translate(x0, y0);
  c.scale(k, k);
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
  if (active('tail')) {
    let prev = null;
    const tail = nframes(27);
    for (let i = Math.max(Math.ceil(r.start * fps()), f - tail); i <= f; i++) {
      const a = (compare ? baselineMap : pointMap).get(i);
      if (!a) continue;
      const [, x, y, n] = a;
      const alpha = 1 - (f - i) / (tail + 1);
      c.globalAlpha = alpha;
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
  if (r.land && f >= r.land[0] && f <= r.end * fps() + 1) {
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
    marks.forEach(([x, y]) => pt(x, y, 7, '#dbff80'));
  }
}
function cancel() {
  mode = '';
  marks = [];
  $('hint').hidden = true;
  $('stage').classList.remove('editing');
  dirty = true;
}
function mark(key) {
  video.pause();
  cancel();
  mode = key;
  $('stage').classList.add('editing');
  $('hint').hidden = false;
  hint();
}
let useService = false,
  compensate = false;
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
  return [transform(0, -t), transform(1, -t), transform(1, 1 + t), transform(0, 1 + t)];
}
function hint() {
  $('hint').textContent =
    mode === 'court'
      ? `${useService ? '前发球线与双打边线交点' : '双打外线'}：点击${['远左', '远右', '近右', '近左'][marks.length]}（${marks.length + 1}/4） · Esc 取消`
      : '点击球触地的位置 · Esc 取消';
}
$('calibrate').onclick = () => {
  video.pause();
  $('formTitle').textContent = '选择场地标定方式';
  $('fields').innerHTML =
    '<p>请选择四个交点都能看清的矩形。按远左、远右、近右、近左的顺序点击。请在当前画面标定。</p><select id="method"><option>两条底线 × 双打边线</option><option>两条前发球线 × 双打边线</option><option>自动寻找完整场线（实验）</option></select><label>补偿镜头平移和缩放<input type="checkbox" id="moving"></label><p>标定后重新估算球路和未锁定的得分。需几秒至数分钟。</p>';
  $('form').returnValue = '';
  $('form').showModal();
  $('form').onclose = () => {
    if ($('form').returnValue === 'apply') {
      compensate = $('moving').checked;
      if ($('method').selectedIndex === 2) {
        const at = frame();
        return run(async () => {
          const result = await api(id + '/court?frame=' + at);
          if (!result) return notify('场线证据不足，请手动标定');
          marks = result.corners;
          mode = 'court';
          draw(at, current());
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const accept = confirm('检查绿色轮廓是否对齐双打外线，确认后应用。');
          cancel();
          if (accept)
            await update((t) =>
              Object.assign(t, { corners: result.corners, reference: at, compensate }),
            );
        });
      }
      useService = $('method').selectedIndex === 1;
      mark('court');
    }
  };
};
$('setLand').onclick = () => {
  if (video.currentTime < current().start || video.currentTime > current().end)
    return notify('请先定位到当前回合内');
  mark('land');
};
overlay.onclick = (e) => {
  if (!mode) return toggle();
  const [k, x, y] = bounds(),
    p = [(e.offsetX - x) / k, (e.offsetY - y) / k];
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
    update((t) => Object.assign(t, { corners, reference: frame(), compensate }));
  } else {
    cancel();
    update((t, r) => {
      r.land = [frame(), ...p];
      r.verified = true;
    });
  }
};
$('clearLand').onclick = () =>
  update((t, r) => {
    r.land = null;
    r.verified = false;
  });
document
  .querySelectorAll('[data-w]')
  .forEach(
    (b) =>
      (b.onclick = () => update((t, r) => (r.winner = r.winner === b.dataset.w ? '' : b.dataset.w))),
  );
$('restore').onclick = () => update(null, true);
$('split').onclick = () => {
  const at = video.currentTime;
  if (at - current().start < 0.2 || current().end - at < 0.2) return notify('请在回合内选择拆分位置');
  update((t, r) => {
    const second = { ...r, start: at };
    r.end = at;
    r.winner = '';
    if (r.land && r.land[0] / fps() < at) {
      second.land = null;
      second.verified = false;
    } else {
      r.land = null;
      r.verified = false;
    }
    t.rallies.splice(idx + 1, 0, second);
  });
};
$('merge').onclick = () =>
  update((t, r) => {
    const next = t.rallies.splice(idx + 1, 1)[0];
    Object.assign(r, next, { start: r.start });
  });
function form(settings) {
  video.pause();
  const r = current();
  $('formTitle').textContent = settings ? '起始比分与边线' : '调整回合区间（秒）';
  const arr = settings ? data.initial : [r.start, r.end];
  $('fields').innerHTML =
    arr
      .map(
        (n, i) =>
          `<label>${(settings ? ['A 近场', 'B 远场'] : ['开始', '结束'])[i]} <input type="number" id="field${i}" step="${settings ? 1 : 0.001}" value="${n}" min="0" required></label>`,
      )
      .join('') +
    (settings
      ? `<label>双打（四人追踪）<input type="checkbox" id="double" ${data.doubles ? 'checked' : ''}></label><label>赛制<select id=target>${[0, 11, 15, 21].map((n) => `<option value=${n} ${(data.target || 0) === n ? 'selected' : ''}>${n ? n + ' 分 · 三局两胜' : '片段累计'}</option>`).join('')}</select></label><p>得分按钮始终指物理近/远场。跨局依规则换边，未决分请先补齐。</p>`
      : '<p>区间不得重叠。移出区间的落点将被清除。</p>');
  $('form').returnValue = '';
  $('form').showModal();
  $('form').onclose = () => {
    if ($('form').returnValue !== 'apply') return;
    update((t, r) => {
      const a = +$('field0').value,
        b = +$('field1').value;
      if (settings) {
        t.initial = [a, b];
        t.doubles = $('double').checked;
        t.target = +$('target').value;
      } else {
        r.start = a;
        r.end = b;
        if (r.land && (r.land[0] / fps() < a || r.land[0] / fps() > b)) {
          r.land = null;
          r.verified = false;
        }
      }
    });
  };
}
$('settings').onclick = () => form(true);
$('trim').onclick = () => form(false);
document.onkeydown = (e) => {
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
run(() => init());
render();
