'use strict';
const MIN_RALLY_LEN = 0.2;
const clampRally = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));

// Work from the original timeline until pointer-up. Only checked neighbours are hard stops.
function editLimits(rows, r, duration) {
  const i = rows.indexOf(r);
  let left = i - 1, right = i + 1;
  while (left >= 0 && !rows[left].selected) left--;
  while (right < rows.length && !rows[right].selected) right++;
  return {
    left, right: right < rows.length ? right : -1,
    min: rows[left]?.end ?? 0,
    max: rows[right]?.start ?? duration,
  };
}

function proposedRange(r, mode, value, limits) {
  const { min, max, left, right } = limits;
  const length = r.end - r.start;
  let { start, end } = r;
  let hit = '';
  if (mode === 'move') {
    const shift = clampRally(value, min - r.start, max - r.end);
    start = Math.max(min, r.start + shift);
    end = Math.min(max, r.end + shift);
  } else if (mode === 'start') {
    start = clampRally(value, min, r.end - Math.min(length, MIN_RALLY_LEN));
  } else {
    end = clampRally(value, r.start + Math.min(length, MIN_RALLY_LEN), max);
  }
  const toLeft = mode === 'move' ? value < 0 : mode === 'start' && value <= min;
  const toRight = mode === 'move' ? value > 0 : mode === 'end' && value >= max;
  if (toLeft && start <= min + 1e-6) {
    start = min;
    hit = left >= 0 ? `已选回合 #${left + 1} 的终点，不能再提前` : '已到视频开头';
  }
  if (toRight && end >= max - 1e-6) {
    end = max;
    hit = right >= 0 ? `已选回合 #${right + 1} 的起点，不能再延后` : '已到视频结尾';
  }
  return { start, end, hit };
}

function overlapsRally(row, range) {
  return row.end > range.start && row.start < range.end;
}

// Subtract the final interval, not the distance swept by the drag. This also handles
// dropping a short rally entirely inside a longer unchecked one, leaving two pieces.
function adjustRallies(rows, r, { start, end }, fps, newUid) {
  if (Math.abs(start - r.start) < 1e-7 && Math.abs(end - r.end) < 1e-7) return {};
  const next = [];
  let affected = 0;
  for (const other of rows) {
    if (other === r) continue;
    if (!overlapsRally(other, { start, end })) {
      next.push(other);
      continue;
    }
    if (other.selected) return { error: '不能覆盖已选回合' };
    affected++;
    // Keep every fragment accepted by workflow.validate_rows (at least 0.1 s).
    const keepLeft = start - other.start >= 0.099999;
    const keepRight = other.end - end >= 0.099999;
    if (keepLeft) {
      const part = { ...other, end: start, edited: true };
      if (keepRight) {
        part.uid = newUid(new Set(rows.map((row) => row.uid)));
        part.winner = '';
      }
      clearOutsideLanding(part, fps);
      next.push(part);
    }
    if (keepRight) {
      const part = { ...other, start: end, edited: true };
      clearOutsideLanding(part, fps);
      next.push(part);
    }
  }
  if (next.length >= 5000) return { error: '调整后超过 5000 个回合，请先合并部分回合' };
  const edited = { ...r, start, end, edited: true };
  clearOutsideLanding(edited, fps);
  next.push(edited);
  next.sort((a, b) => a.start - b.start);
  return { rows: next, affected };
}

function clearOutsideLanding(r, fps) {
  if (!r.land) return;
  const at = Array.isArray(r.land) ? Number(r.land[0]) / fps : NaN;
  if (!Number.isFinite(at) || at < r.start || at > r.end) {
    r.land = null;
    r.verified = false;
  }
}

// Independent rally selection page. Loaded before app.js; exposes window.selectionUI.
(() => {
  const HISTORY_MAX = 60;
  const UID_RE = /^[A-Za-z0-9_-]{1,64}$/;
  const DUR_FILTERS = [
    ['ge15', '15s+', (d) => d >= 15],
    ['15-30', '15–30s', (d) => d >= 15 && d < 30],
    ['ge30', '30s+', (d) => d >= 30],
  ];

  let section = null;
  let refs = null;
  const state = {
    id: null,
    visible: false,
    rallies: [],
    undo: [],
    currentUid: null,
    filter: 'ge15',
    adding: false,
    loop: false,
    previewing: false,
    exportOpen: false,
    busy: false,
    drag: null,
    pendingSeek: null,
    guardUntil: 0,
    mediaSrc: '',
    denoise: false,
    denoiseBusy: false,
    exportDenoise: false,
  };
  let editSeq = 0;
  let savedSeq = 0;
  let saving = false;
  let pendingSave = false;
  let saveError = null;
  let saveRun = Promise.resolve();
  let rafId = 0;
  let thumbObserver = null;
  const cardMap = new Map();

  // ---------- small utilities ----------
  const round3 = (x) => Math.round(x * 1000) / 1000;
  const errMsg = (e) => (e && e.message ? e.message : String(e || '未知错误'));
  const clone = (x) => JSON.parse(JSON.stringify(x));

  const totalDuration = () => data.duration;
  const padding = () => data.workflow.padding;
  function clipRange(r) {
    const list = state.rallies;
    const i = list.indexOf(r);
    let left = i - 1, right = i + 1;
    if (r.selected) {
      while (left >= 0 && !list[left].selected) left--;
      while (right < list.length && !list[right].selected) right++;
    }
    return [
      Math.max(r.start - padding(), left < 0 ? 0 : (list[left].end + r.start) / 2),
      Math.min(r.end + padding(), right >= list.length ? totalDuration() : (list[right].start + r.end) / 2),
    ];
  }
  function rallyLen(r) {
    const n = Number(r.end) - Number(r.start);
    return Math.round(n * 1e6) / 1e6;
  }
  function validUid(u) {
    return typeof u === 'string' && UID_RE.test(u);
  }
  function genUid(used) {
    for (let n = 0; n < 100; n++) {
      let u = '';
      try {
        if (window.crypto && typeof window.crypto.randomUUID === 'function')
          u = window.crypto.randomUUID();
      } catch (e) {}
      if (!validUid(u))
        u = 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
      if (!used.has(u)) return u;
    }
    return 'r' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }
  function normalizeList(list) {
    const used = new Set();
    return list.map((src) => {
      const r = clone(src || {});
      if (!validUid(r.uid) || used.has(r.uid)) r.uid = genUid(used);
      used.add(r.uid);
      r.selected = !!r.selected;
      r.edited = !!r.edited;
      const s = Number(r.start);
      const e = Number(r.end);
      r.start = Number.isFinite(s) ? s : 0;
      r.end = Number.isFinite(e) ? e : r.start;
      if (!('land' in r)) r.land = null;
      if (!('winner' in r)) r.winner = '';
      if (!('verified' in r)) r.verified = false;
      return r;
    });
  }
  const findRally = (uid) => state.rallies.find((r) => r.uid === uid) || null;
  const current = () => (state.currentUid ? findRally(state.currentUid) : null);
  function anomalyReason(r, i) {
    if (r.anomaly) return typeof r.anomaly === 'string' ? r.anomaly : '标记异常';
    const all = state.rallies;
    const dur = totalDuration();
    const s = Number(r.start);
    const e = Number(r.end);
    if (!Number.isFinite(s) || !Number.isFinite(e)) return '时间无效';
    if (s < -1e-6) return '起点早于视频开始';
    if (e > dur + 0.001) return '终点超出视频时长';
    if (e - s < 0.1 - 1e-6) return '时长不足 0.1 秒';
    if (i > 0 && s < Number(all[i - 1].end) - 0.001) return '与上一回合重叠';
    if (i < all.length - 1 && e > Number(all[i + 1].start) + 0.001) return '与下一回合重叠';
    if (r.fallback) return '未能识别有效回合';
    if (r.land) {
      if (!Array.isArray(r.land) || !Number.isFinite(Number(r.land[0]))) return '落点数据异常';
      const t = Number(r.land[0]) / fps();
      if (t < s - 0.001 || t > e + 0.001) return '落点时间超出回合';
    }
    return '';
  }
  function visibleList() {
    return state.rallies.map((r, i) => ({ r, i })).filter(({ r }) => matchesFilter(r));
  }
  function ensureCurrentVisible() {
    const vis = visibleList();
    if (vis.some((x) => x.r.uid === state.currentUid)) return;
    state.currentUid = vis[0]?.r.uid ?? null;
    if (state.visible && refs && state.mediaSrc) {
      pauseAndStop();
      if (current()) seekTo(clipRange(current())[0], false);
    }
  }
  function selectedStats() {
    let count = 0,
      actual = 0,
      clip = 0;
    let last = 0;
    for (const r of state.rallies) {
      if (!r.selected) continue;
      count++;
      actual += rallyLen(r);
      const end = Math.min(totalDuration(), r.end + padding());
      clip += end - Math.max(last, r.start - padding());
      last = end;
    }
    return { count, actual, clip };
  }
  function plainRallies() {
    return state.rallies.map((r) => clone(r));
  }
  function applyRange(r, range) {
    const { hit } = range;
    const result = adjustRallies(state.rallies, r, range, fps(), genUid);
    if (result.error) return notify(result.error);
    if (result.rows) {
      pushHistory();
      state.rallies = result.rows;
      persist();
    }
    const detail = result.affected ? `已调整 ${result.affected} 个未选回合，可撤销` : '';
    if (hit || detail) notify([hit, detail].filter(Boolean).join('。'));
  }

  // ---------- history / saving ----------
  function pushHistory() {
    state.undo.push({ rallies: clone(state.rallies), currentUid: state.currentUid });
    if (state.undo.length > HISTORY_MAX) state.undo.shift();
  }
  function hasPendingSave() {
    return saving || pendingSave || !!saveError || savedSeq < editSeq;
  }
  function scheduleSave() {
    pendingSave = true;
    saveError = null;
    if (!saving) {
      saving = true;
      saveRun = runSaveLoop().finally(() => {
        saving = false;
        if (pendingSave) scheduleSave();
        renderHead();
      });
    }
    renderHead();
    return saveRun;
  }
  async function runSaveLoop() {
    while (pendingSave) {
      pendingSave = false;
      const seq = editSeq;
      const snap = plainRallies();
      const idAt = state.id;
      try {
        const out = await saveSelection(snap);
        savedSeq = Math.max(savedSeq, seq);
        if (idAt === state.id) {
          saveError = null;
          // The host updates data and returns it; local state stays authoritative
          // for edits made while the request was in flight.
          if (out && idAt === state.id) renderHead();
        }
      } catch (err) {
        if (idAt === state.id) {
          saveError = err;
          pendingSave = false;
          notify('保存失败：' + errMsg(err));
          break;
        }
        notify('保存失败：' + errMsg(err));
        if (!pendingSave) break;
      }
      renderHead();
    }
  }
  async function flush() {
    if (pendingSave && !saving) scheduleSave();
    while (saving) {
      const run = saveRun;
      try {
        await run;
      } catch (e) {}
    }
    return !saveError && !pendingSave && savedSeq >= editSeq;
  }
  function persist() {
    editSeq++;
    if (current() && !matchesFilter(current())) state.filter = 'all';
    render();
    scheduleSave();
  }

  // ---------- DOM construction ----------
  const TEMPLATE = `
    <div class="sel-head taskHead">
      <div class="taskCopy">
        <span class="eyebrow">STEP 02 · 片段选择</span>
        <div class="taskTitleRow">
          <h1>选择要保留的回合</h1>
          <button type="button" class="sel-summary" data-ref="summary" data-act="selected" title="仅查看已选回合"></button>
        </div>
        <p data-ref="direction"></p>
      </div>
      <div class="taskButtons">
        <span class="sel-save" role="status" data-ref="saveStatus">已保存</span>
        <button type="button" class="sel-btn" data-act="retry" hidden>重试保存</button>
        <button type="button" class="sel-btn" data-act="collection" title="把当前勾选的回合加入多源合集">加入合集</button>
        <button type="button" class="sel-btn" data-act="export">导出纯净视频</button>
        <button type="button" class="sel-btn lime" data-act="confirm">确认并进入球路分析 →</button>
      </div>
    </div>
    <div class="sel-exportbar" data-ref="exportBar" hidden>
      <span class="sel-export-title">导出设置</span>
      <span data-ref="exportText"></span>
      <label class="sel-denoise-opt"><input type="checkbox" data-ref="exportDenoise" /> 音频降噪</label>
      <div class="sel-space"></div>
      <button type="button" class="sel-btn" data-act="exportCancel">取消</button>
      <button type="button" class="sel-btn lime" data-act="exportGo">确认导出</button>
    </div>
    <div class="sel-body">
      <div class="sel-player">
        <div class="sel-sortrow sel-section-head"><span class="eyebrow">预览</span><h2>片段回放</h2><div class="sel-space"></div><small data-ref="media"></small></div>
        <div class="sel-stage">
          <video class="sel-video" data-ref="video" playsinline preload="metadata"></video>
          <span class="sel-stage-badge" data-ref="badge"></span>
        </div>
        <div class="sel-transport">
          <div class="sel-group">
            <button type="button" class="sel-btn sel-btn-icon" data-act="prev" title="上一回合 ↑" aria-label="上一回合">❮</button>
            <button type="button" class="sel-btn sel-play" data-act="play" title="播放 / 暂停 空格" aria-label="播放或暂停">▶</button>
            <button type="button" class="sel-btn sel-btn-icon" data-act="next" title="下一回合 ↓" aria-label="下一回合">❯</button>
            <span class="sel-time" data-ref="time">00:00.00 / 00:00.00</span>
          </div>
          <div class="sel-space"></div>
          <div class="sel-group sel-options">
            <button type="button" class="sel-btn sel-toggle" data-act="slow" aria-pressed="false">慢放</button>
            <button type="button" class="sel-btn sel-toggle" data-act="denoise" aria-pressed="false" title="播放降噪后的声音，关闭则播放原声">降噪</button>
            <button type="button" class="sel-btn sel-toggle" data-act="loop" title="回合循环 r">循环</button>
            <button type="button" class="sel-btn sel-btn-icon" data-act="fullscreen" title="全屏预览" aria-label="全屏预览">⛶</button>
            <button type="button" class="sel-btn sel-jump" data-act="list">选回合 ↓</button>
            <button type="button" class="sel-btn sel-toggle" data-act="preview" title="按顺序连续播放已选回合">连播已选</button>
          </div>
        </div>
        <div class="sel-sortrow sel-trim-head"><div><span class="eyebrow">精调</span><h2>调整起止</h2></div><small>拖动两端调整时长，中间平移；覆盖未选片段会自动裁剪</small><div class="sel-space"></div>
        </div>
        <div class="sel-tl">
          <div class="sel-track" data-ref="track">
            <div class="sel-bands" data-ref="bands"></div>
            <div class="sel-pad" data-ref="pad" hidden></div>
            <div class="sel-rally" data-ref="range" data-drag="move" hidden>
              <span class="sel-grip" data-drag="move" title="拖动整体平移"></span>
              <span class="sel-handle start" data-drag="start" title="拖动调整起点"></span>
              <span class="sel-handle end" data-drag="end" title="拖动调整终点"></span>
            </div>
            <div class="sel-playhead" data-ref="playhead"></div>
          </div>
          <div class="sel-tlmeta">
            <div class="sel-boundary"><span>起点</span>
              <button type="button" data-nudge="start-" title="起点提前 0.1 秒">−</button><output data-ref="start"></output><button type="button" data-nudge="start+" title="起点延后 0.1 秒">＋</button>
            </div>
            <div class="sel-boundary"><span>终点</span>
              <button type="button" data-nudge="end-" title="终点提前 0.1 秒">−</button><output data-ref="end"></output><button type="button" data-nudge="end+" title="终点延后 0.1 秒">＋</button>
            </div>
            <span class="sel-cur-info" data-ref="curInfo"></span>
          </div>
        </div>
        <div class="sel-editgroup">
            <button type="button" class="sel-btn" data-act="split">在此拆分</button>
            <button type="button" class="sel-btn" data-act="merge" title="合并时间上相邻的下一段">合并下段</button>
            <button type="button" class="sel-btn" data-act="add" title="在回合间隙手动新增">新增回合</button>
            <button type="button" class="sel-btn" data-act="undo" title="撤销 Ctrl+Z">↶ 撤销</button>
          </div>
      </div>
      <div class="sel-side">
        <div class="sel-filters">
          <div class="sel-sortrow">
            <div><span class="eyebrow">回合</span><h2>回合列表</h2></div>
            <small data-ref="visibleCount"></small><div class="sel-space"></div>
            <button type="button" class="sel-btn" data-act="resetFilters" title="找回不足 15 秒的回合">查看全部回合</button>
          </div>
          <div class="sel-chips" data-ref="durChips"></div>
        </div>
        <div class="sel-batch">
          <label><input type="checkbox" data-ref="groupCheck"> 全选本组</label>
          <div class="sel-space"></div>
          <small data-ref="batchInfo"></small>
        </div>
        <div class="sel-cards" data-ref="cards" aria-label="回合卡片列表"></div>
        <div class="sel-empty" data-ref="empty" hidden>没有匹配的回合，可点「查看全部回合」手动选择。</div>
      </div>
    </div>`;

  function ensureDom() {
    if (refs) return;
    section = $('selection');
    section.classList.add('sel-root');
    section.innerHTML = TEMPLATE;
    const q = (name) => section.querySelector(`[data-ref="${name}"]`);
    const act = {};
    section.querySelectorAll('[data-act]').forEach((b) => {
      act[b.dataset.act] = b;
    });
    refs = {
      summary: q('summary'),
      direction: q('direction'),
      media: q('media'),
      saveStatus: q('saveStatus'),
      exportBar: q('exportBar'),
      exportText: q('exportText'),
      exportDenoise: q('exportDenoise'),
      video: q('video'),
      badge: q('badge'),
      time: q('time'),
      groupCheck: q('groupCheck'),
      track: q('track'),
      bands: q('bands'),
      pad: q('pad'),
      range: q('range'),
      playhead: q('playhead'),
      curInfo: q('curInfo'),
      start: q('start'), end: q('end'),
      durChips: q('durChips'),
      visibleCount: q('visibleCount'),
      cards: q('cards'),
      batchInfo: q('batchInfo'),
      empty: q('empty'),
      act,
      _lastTimeText: '',
    };
    state.speed = 1;
    cardMap.clear();
    thumbObserver = null;
    if ('IntersectionObserver' in window) {
      thumbObserver = new IntersectionObserver(
        (entries) => {
          for (const en of entries) {
            if (!en.isIntersecting) continue;
            const uid = en.target.dataset.uid;
            const c = cardMap.get(uid);
            if (c && c.thumb === en.target) {
              thumbObserver.unobserve(en.target);
              requestThumb(c);
            }
          }
        },
        { root: refs.cards, rootMargin: '220px 0px' },
      );
    }
    buildChips();
    bindStaticEvents();
  }

  function buildChips() {
    const mk = (attr, key, label) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'sel-btn sel-chip';
      b.dataset[attr] = key;
      b.textContent = label;
      return b;
    };
    refs.durChips.replaceChildren(
      ...DUR_FILTERS.map(([key, label]) => mk('dur', key, label)),
    );
  }

  function bindStaticEvents() {
    const v = refs.video;
    v.addEventListener('click', togglePlay);
    v.addEventListener('play', () => renderTransport());
    v.addEventListener('pause', () => renderTransport());
    v.addEventListener('ended', onEnded);
    v.addEventListener('seeked', () => {
      state.guardUntil = 0;
    });
    v.addEventListener('error', () => {
      if (state.visible && !state.denoiseBusy) {
        notify('无法解码回放，请检查浏览器是否支持 H.264/AAC 格式的 MP4');
      }
    });
    v.addEventListener('loadedmetadata', () => {
      if (state.visible && state.pendingSeek != null) {
        const t = state.pendingSeek;
        state.pendingSeek = null;
        try {
          v.currentTime = clampRally(t, 0, totalDuration());
        } catch (e) {}
      }
      updatePlayheadUi(v.currentTime || 0);
      renderTransport();
    });
    section.addEventListener('click', onSectionClick);
    refs.groupCheck.onchange = () => batchSelect(refs.groupCheck.checked);
    if (refs.exportDenoise) {
      refs.exportDenoise.onchange = () => {
        state.exportDenoise = refs.exportDenoise.checked;
      };
    }
    refs.track.addEventListener('pointerdown', onTrackPointerDown);
  }

  function onSectionClick(e) {
    const target = e.target;
    if (!target || !target.closest) return;
    const chip = target.closest('[data-dur]');
    if (chip) return setDurationFilter(chip.dataset.dur);
    const nudgeBtn = target.closest('[data-nudge]');
    if (nudgeBtn && section.contains(nudgeBtn)) {
      nudge(nudgeBtn.dataset.nudge);
      return;
    }
    const actBtn = target.closest('[data-act]');
    if (actBtn && section.contains(actBtn)) handleAct(actBtn.dataset.act);
  }

  function handleAct(act) {
    switch (act) {
      case 'prev':
        moveSelection(-1);
        break;
      case 'next':
        moveSelection(1);
        break;
      case 'slow':
        state.speed = state.speed === 0.5 ? 1 : 0.5;
        refs.video.playbackRate = state.speed;
        renderTransport();
        break;
      case 'denoise':
        toggleDenoise();
        break;
      case 'fullscreen':
        toggleFullscreen(section.querySelector('.sel-player'));
        break;
      case 'play':
        togglePlay();
        break;
      case 'loop':
        toggleLoop();
        break;
      case 'list':
        section.querySelector('.sel-side').scrollIntoView({ block: 'start' });
        break;
      case 'preview':
        togglePreview();
        break;
      case 'split':
        splitRally();
        break;
      case 'merge':
        mergeDown();
        break;
      case 'add':
        addRally();
        break;
      case 'undo':
        undo();
        break;
      case 'selected':
        setDurationFilter(state.filter === 'selected' ? 'ge15' : 'selected');
        break;
      case 'resetFilters':
        setDurationFilter('all');
        break;
      case 'confirm':
        doConfirm();
        break;
      case 'collection':
        addToCollection();
        break;
      case 'export':
        openExport();
        break;
      case 'exportGo':
        doExport();
        break;
      case 'exportCancel':
        state.exportOpen = false;
        renderHead();
        break;
      case 'retry':
        scheduleSave();
        break;
    }
  }

  // ---------- rendering ----------
  function render() {
    if (!refs) return;
    renderHead();
    renderChips();
    renderCards();
    renderTimeline();
    renderTransport();
    syncButtons();
  }

  function renderHead() {
    if (!refs) return;
    const st = selectedStats();
    refs.summary.textContent = `${state.filter === 'selected' ? '仅看已选' : '已选'} ${st.count} / ${state.rallies.length} 段 · 对抗 ${st.actual.toFixed(1)} 秒`;
    refs.direction.textContent = !st.count ? '勾选至少一个回合才能继续。没有长回合？选择「查看全部回合」查看短片段。' :
      state.rallies.some((r) => r.fallback) ? '未能可靠识别回合，请先拆分原片，再勾选需要的片段。' :
      `点击卡片预览，勾选要保留的回合。筛选不改变勾选结果，预计导出 ${st.clip.toFixed(1)} 秒。`;
    let cls = 'ok';
    let text = '已保存';
    if (saveError) {
      cls = 'error';
      text = '保存失败：' + errMsg(saveError);
    } else if (saving || pendingSave || savedSeq < editSeq) {
      cls = 'saving';
      text = '保存中…';
    }
    refs.saveStatus.className = 'sel-save ' + cls;
    refs.saveStatus.textContent = text;
    refs.saveStatus.title = saveError ? errMsg(saveError) : text;
    if (refs.act.retry) refs.act.retry.hidden = !saveError;
    if (refs.act.confirm) refs.act.confirm.disabled = state.busy || !st.count;
    if (refs.act.collection) refs.act.collection.disabled = state.busy || !st.count;
    if (refs.act.export) refs.act.export.disabled = state.busy || !st.count;
    if (refs.act.exportGo) refs.act.exportGo.disabled = state.busy;
    if (refs.exportBar) refs.exportBar.hidden = !state.exportOpen;
    if (state.exportOpen && refs.exportText) {
      refs.exportText.textContent = `导出 ${st.count} 个回合 · ${st.clip.toFixed(1)} 秒 · ${exportSize()}，不叠加分析内容。`;
    }
    if (refs.exportDenoise) refs.exportDenoise.checked = state.exportDenoise;
  }

  function renderChips() {
    if (!refs) return;
    refs.durChips.querySelectorAll('[data-dur]').forEach((b) => {
      const f = DUR_FILTERS.find((x) => x[0] === b.dataset.dur);
      const on = state.filter === b.dataset.dur;
      b.classList.toggle('sel-on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      if (f) {
        let n = 0;
        for (const r of state.rallies) if (f[2](rallyLen(r))) n++;
        b.textContent = `${f[1]} · ${n}`;
        b.title = `${f[1]}：${n} 个回合${b.dataset.dur === 'ge15' ? '（默认）' : ''}`;
      }
    });
    refs.summary.setAttribute('aria-pressed', state.filter === 'selected');
    refs.summary.title = state.filter === 'selected' ? '返回 15s+' : '仅查看已选回合';
    refs.act.resetFilters.classList.toggle('sel-on', state.filter === 'all');
  }

  function makeCard(uid) {
    const el = document.createElement('article');
    el.className = 'sel-card';
    el.dataset.uid = uid;
    el.tabIndex = 0;
    el.onkeydown = (e) => {
      if (e.target === el && e.key === 'Enter') el.click();
    };
    el.innerHTML =
      '<label class="sel-check" title="勾选回合"><input type="checkbox" aria-label="勾选回合"></label>' +
      '<div class="sel-thumb" data-uid=""><img alt="" decoding="async"></div>' +
      '<div class="sel-info">' +
      '<div class="sel-row"><b class="sel-num"></b><span class="sel-dur"></span></div>' +
      '<div class="sel-times"></div>' +
      '<div class="sel-badges"></div>' +
      '</div>';
    const c = {
      el,
      chk: el.querySelector('input'),
      thumb: el.querySelector('.sel-thumb'),
      img: el.querySelector('img'),
      num: el.querySelector('.sel-num'),
      dur: el.querySelector('.sel-dur'),
      times: el.querySelector('.sel-times'),
      badges: el.querySelector('.sel-badges'),
      observed: false,
    };
    c.chk.addEventListener('change', () => onCheck(uid, c.chk.checked));
    c.img.addEventListener('load', () => {
      c.thumb.classList.remove('loading', 'fail');
      c.thumb.classList.add('loaded');
    });
    c.img.addEventListener('error', () => {
      c.img.removeAttribute('src');
      c.thumb.classList.remove('loading', 'loaded');
      c.thumb.classList.add('fail');
    });
    el.addEventListener('click', (e) => {
      if (e.target.closest && e.target.closest('.sel-check')) return;
      selectCard(uid, { seek: true, scroll: false });
      if (matchMedia('(max-width: 890px)').matches) refs.video.scrollIntoView({ block: 'start' });
    });
    return c;
  }

  function thumbFrame(r) {
    const f = fps();
    const max = Math.max(0, Math.round((totalDuration() || Number(r.end) || 0) * f) - 1);
    let n = null;
    if (r.land && Array.isArray(r.land) && Number.isFinite(Number(r.land[0]))) n = Number(r.land[0]);
    if (!Number.isFinite(n)) n = Math.round((((Number(r.start) || 0) + (Number(r.end) || 0)) / 2) * f);
    n = Math.round(n);
    return clampRally(Number.isFinite(n) ? n : 0, 0, max);
  }

  function requestThumb(c) {
    if (!refs || !safeId()) return;
    const frame = Number(c.thumb.dataset.frame) || 0;
    const url = `/${encodeURIComponent(state.id)}/thumb?frame=${frame}`;
    if (c.img.getAttribute('src') === url) return;
    c.thumb.classList.remove('fail', 'loaded');
    c.thumb.classList.add('loading');
    c.img.src = url;
  }

  function safeId() {
    return typeof state.id === 'string' && /^[A-Za-z0-9_-]{1,64}$/.test(state.id);
  }

  function updateCardThumb(c, r) {
    const frame = thumbFrame(r);
    const key = String(frame);
    c.thumb.dataset.uid = r.uid;
    const changed = c.thumb.dataset.frame !== key;
    if (changed) c.thumb.dataset.frame = key;
    if (c.img.getAttribute('src')) {
      if (changed) requestThumb(c);
      return;
    }
    if (!thumbObserver) {
      requestThumb(c);
    } else if (!c.observed) {
      c.observed = true;
      thumbObserver.observe(c.thumb);
    }
  }

  function updateCard(c, r, i) {
    const selected = !!r.selected;
    const reason = anomalyReason(r, i);
    c.el.classList.toggle('sel-selected', selected);
    c.el.classList.toggle('active', r.uid === state.currentUid);
    c.el.classList.toggle('anomaly', !!reason);
    c.chk.checked = selected;
    c.chk.setAttribute('aria-label', `勾选回合 ${i + 1}`);
    c.num.textContent = `回合 ${String(i + 1).padStart(2, '0')}`;
    c.el.setAttribute('aria-current', String(r.uid === state.currentUid));
    c.dur.textContent = `${rallyLen(r).toFixed(1)} s`;
    c.times.textContent = `${clock(r.start)} – ${clock(r.end)}`;
    const badges = [];
    if (r.uid === state.currentUid) badges.push(['预览中', 'sel-badge selected']);
    if (reason) badges.push(['疑似异常', 'sel-badge anomaly', reason]);
    if (r.edited) badges.push(['已修改', 'sel-badge edited']);
    c.badges.replaceChildren(
      ...badges.map(([text, cls, title]) => {
        const s = document.createElement('span');
        s.className = cls;
        s.textContent = text;
        if (title) s.title = title;
        return s;
      }),
    );
    c.el.title = reason ? `疑似异常：${reason}` : '';
    updateCardThumb(c, r);
  }

  function renderCards() {
    if (!refs) return;
    const list = visibleList();
    const seen = new Set(list.map((x) => x.r.uid));
    for (const [uid, c] of [...cardMap]) {
      if (seen.has(uid)) continue;
      if (thumbObserver) thumbObserver.unobserve(c.thumb);
      c.el.remove();
      cardMap.delete(uid);
    }
    let cursor = refs.cards.firstChild;
    for (const { r, i } of list) {
      let c = cardMap.get(r.uid);
      if (!c) {
        c = makeCard(r.uid);
        cardMap.set(r.uid, c);
      }
      updateCard(c, r, i);
      if (c.el !== cursor) refs.cards.insertBefore(c.el, cursor);
      else cursor = cursor.nextSibling;
    }
    refs.empty.hidden = list.length > 0;
    refs.cards.hidden = !list.length;
    refs.visibleCount.textContent = `显示 ${list.length} / ${state.rallies.length}`;
    const selected = list.filter(({ r }) => r.selected).length;
    refs.groupCheck.checked = !!list.length && selected === list.length;
    refs.groupCheck.indeterminate = selected > 0 && selected < list.length;
    refs.groupCheck.disabled = !list.length;
    refs.batchInfo.textContent = `本组已选 ${selected} / ${list.length}`;
  }

  function pctValue(sec, dur) {
    const p = dur > 0 ? (Number(sec) / dur) * 100 : 0;
    return Math.max(0, Math.min(100, Number.isFinite(p) ? p : 0)) + '%';
  }

  // A 10-second rally on an hour-long recording would otherwise be only two pixels wide.
  let windowStart = 0, windowLength = 0;
  function renderTimeline() {
    if (!refs) return;
    const active = current();
    const zoom = active && !state.adding;
    const dur = zoom ? Math.min(totalDuration(), rallyLen(active) + 10) : totalDuration();
    windowStart = zoom ? clampRally(active.start - 5, 0, totalDuration() - dur) : 0;
    windowLength = dur;
    drawBands();
    updateRangeDom();
  }
  function drawBands() {
    const dur = windowLength;
    const nodes = state.rallies.filter((r) => r.end > windowStart && r.start < windowStart + dur).map((r) => {
      const b = document.createElement('span');
      b.className = 'sel-band' + (r.uid === state.currentUid ? ' active' : r.selected ? ' protected' : '');
      b.hidden = !!state.drag?.preview && r.uid === state.currentUid;
      const start = Math.max(windowStart, r.start);
      b.style.left = pctValue(start - windowStart, dur);
      const w = Math.min(r.end, windowStart + dur) - start;
      b.style.width = pctValue(w, dur);
      return b;
    });
    refs.bands.replaceChildren(...nodes);
  }

  function updateRangeDom() {
    if (!refs) return;
    const preview = state.drag?.preview;
    const r = preview || current();
    const dur = windowLength;
    if (!r || state.adding) {
      refs.range.hidden = true;
      refs.pad.hidden = true;
      refs.curInfo.textContent = state.adding ? '点击完整时间轴上的空白处新增回合' : '没有可编辑的回合';
      refs.start.textContent = refs.end.textContent = '—';
      refs.badge.textContent = '';
      return;
    }
    const idx = state.rallies.indexOf(current());
    const reason = preview ? preview.hit : anomalyReason(r, idx);
    const [cs, ce] = preview ? [r.start, r.end] : clipRange(r);
    refs.range.hidden = false;
    refs.range.style.left = pctValue(r.start - windowStart, dur);
    refs.range.style.right = pctValue(Math.max(0, windowStart + dur - r.end), dur);
    const pad = padding();
    refs.pad.hidden = !!preview || !(pad > 0);
    refs.pad.style.left = pctValue(cs - windowStart, dur);
    refs.pad.style.width = pctValue(Math.max(0, ce - cs), dur);
    refs.start.textContent = clock(r.start);
    refs.end.textContent = clock(r.end);
    const overlap = preview && state.rallies.some((row, i) => i !== idx && overlapsRally(row, preview));
    refs.curInfo.textContent = reason || (overlap ? '松开将裁剪覆盖的未选回合' : `时长 ${rallyLen(r).toFixed(2)} 秒`);
    refs.badge.textContent = `回合 ${String(idx + 1).padStart(2, '0')}`;
  }

  function renderTransport() {
    if (!refs) return;
    const v = refs.video;
    if (refs.act.play) {
      const paused = v.paused;
      refs.act.play.textContent = paused ? '▶' : 'Ⅱ';
      refs.act.play.title = paused ? '播放（空格）' : '暂停（空格）';
      refs.act.play.setAttribute('aria-label', paused ? '播放' : '暂停');
    }
    if (refs.act.loop) {
      refs.act.loop.classList.toggle('sel-on', state.loop);
      refs.act.loop.setAttribute('aria-pressed', state.loop ? 'true' : 'false');
      refs.act.loop.textContent = state.loop ? '循环 开' : '循环';
    }
    if (refs.act.preview) {
      refs.act.preview.classList.toggle('sel-on', state.previewing);
      refs.act.preview.setAttribute('aria-pressed', state.previewing ? 'true' : 'false');
      refs.act.preview.textContent = state.previewing ? '停止连续预览' : '连播已选';
    }
    refs.act.slow.classList.toggle('sel-on', state.speed === 0.5);
    refs.act.slow.setAttribute('aria-pressed', state.speed === 0.5);
    if (refs.act.denoise) {
      refs.act.denoise.classList.toggle('sel-on', state.denoise);
      refs.act.denoise.setAttribute('aria-pressed', state.denoise ? 'true' : 'false');
      refs.act.denoise.disabled = state.denoiseBusy;
    }
  }

  function setDisabled(el, disabled) {
    if (el) el.disabled = !!disabled;
  }

  function syncButtons() {
    if (!refs || !refs.act) return;
    const r = current();
    const idx = r ? state.rallies.indexOf(r) : -1;
    const vis = visibleList();
    const has = !!r && !state.adding;
    refs.act.preview.disabled = state.adding || !state.rallies.some((r) => r.selected);
    refs.act.add.textContent = state.adding ? '取消新增' : '新增回合';
    setDisabled(refs.act.split, !has);
    setDisabled(refs.act.merge, !has || idx >= state.rallies.length - 1);
    setDisabled(refs.act.loop, !has);
    setDisabled(refs.act.play, !has);
    setDisabled(refs.act.prev, !vis.length);
    setDisabled(refs.act.next, !vis.length);
    setDisabled(refs.act.undo, !state.undo.length);
    section.querySelectorAll('[data-nudge]').forEach((b) => setDisabled(b, !has));
    setDisabled(refs.act.confirm, state.busy || !state.rallies.some((r) => r.selected));
    setDisabled(refs.act.collection, state.busy || !state.rallies.some((r) => r.selected));
    setDisabled(refs.act.export, state.busy || !state.rallies.some((r) => r.selected));
    setDisabled(refs.act.exportGo, state.busy);
  }

  function updatePlayheadUi(t) {
    if (!refs) return;
    const dur = totalDuration();
    const val = Number.isFinite(t) ? t : 0;
    refs.playhead.style.left = pctValue(val - windowStart, windowLength);
    const text = `${clock(val)} / ${clock(dur)}`;
    if (text !== refs._lastTimeText) {
      refs._lastTimeText = text;
      refs.time.textContent = text;
    }
  }

  // ---------- playback ----------
  function startRaf() {
    if (rafId) return;
    const step = () => {
      rafId = 0;
      if (!state.visible) return;
      tick();
      rafId = requestAnimationFrame(step);
    };
    rafId = requestAnimationFrame(step);
  }
  function stopRaf() {
    if (rafId) cancelAnimationFrame(rafId);
    rafId = 0;
  }
  function tick() {
    if (!state.visible || !refs) return;
    const v = refs.video;
    const r = current();
    if (state.drag?.preview) panDrag(state.drag);
    updatePlayheadUi(v.currentTime || 0);
    if (!r || v.paused || v.seeking || state.drag) return;
    if (performance.now() < state.guardUntil) return;
    const [cs, ce] = clipRange(r);
    const t = v.currentTime;
    if (t >= ce - 0.015) {
      if (state.previewing) {
        state.guardUntil = performance.now() + 400;
        if (!advancePreview()) {
          try {
            v.pause();
          } catch (e) {}
        }
      } else if (state.loop) {
        try {
          v.currentTime = cs;
        } catch (e) {}
      } else {
        try {
          v.pause();
        } catch (e) {}
        if (ce < totalDuration() - 0.005) {
          try {
            v.currentTime = ce;
          } catch (e) {}
        }
      }
    }
  }
  function onEnded() {
    if (!state.visible || !refs) return;
    if (state.previewing) {
      if (performance.now() < state.guardUntil) return;
      if (!advancePreview()) refs.video.pause();
      return;
    }
    const r = current();
    if (state.loop && r) {
      const [cs] = clipRange(r);
      try {
        refs.video.currentTime = cs;
      } catch (e) {}
      const p = refs.video.play();
      if (p && p.catch) p.catch(() => {});
    }
    renderTransport();
  }
  function stopPreview() {
    if (!state.previewing) return;
    state.previewing = false;
    renderTransport();
  }
  function pauseAndStop() {
    stopPreview();
    if (refs && refs.video) refs.video.pause();
  }
  function seekTo(t, keepPreview) {
    if (!keepPreview) stopPreview();
    const v = refs && refs.video;
    if (!v) return;
    const dur = totalDuration();
    t = clampRally(Number(t) || 0, 0, dur);
    state.pendingSeek = null;
    if (v.readyState >= 1) {
      try {
        v.currentTime = t;
      } catch (e) {
        state.pendingSeek = t;
      }
    } else state.pendingSeek = t;
    updatePlayheadUi(t);
  }
  function togglePlay() {
    if (!refs) return;
    const v = refs.video;
    const r = current();
    if (!r) return;
    if (!v.paused) {
      v.pause();
      return;
    }
    const [cs, ce] = clipRange(r);
    if (v.ended || v.currentTime < cs - 0.01 || v.currentTime >= ce - 0.01) {
      state.pendingSeek = null;
      try {
        v.currentTime = cs;
      } catch (e) {}
    }
    const p = v.play();
    if (p && p.catch) p.catch((err) => notify('无法播放视频：' + errMsg(err)));
  }
  function toggleLoop() {
    if (!current()) return;
    state.loop = !state.loop;
    renderTransport();
    syncButtons();
  }
  function startPreview() {
    const sel = state.rallies.filter((r) => r.selected);
    if (!sel.length) {
      notify('请先勾选要预览的回合');
      return;
    }
    let pos = sel.findIndex((r) => r.uid === state.currentUid);
    if (pos < 0) pos = 0;
    state.previewing = true;
    selectCard(sel[pos].uid, { seek: true, keepPreview: true, scroll: true });
    renderTransport();
    const p = refs.video.play();
    if (p && p.catch)
      p.catch((err) => {
        state.previewing = false;
        renderTransport();
        notify('无法播放视频：' + errMsg(err));
      });
  }
  function togglePreview() {
    if (state.previewing) {
      stopPreview();
      refs.video.pause();
    } else startPreview();
  }
  function advancePreview() {
    const sel = state.rallies.filter((r) => r.selected);
    if (!sel.length) {
      stopPreview();
      return false;
    }
    const pos = sel.findIndex((r) => r.uid === state.currentUid);
    const next = pos >= 0 ? sel[pos + 1] : sel[0];
    if (!next) {
      stopPreview();
      return false;
    }
    state.guardUntil = performance.now() + 400;
    selectCard(next.uid, { seek: true, keepPreview: true, scroll: true });
    const p = refs.video.play();
    if (p && p.catch)
      p.catch((err) => {
        if (state.visible) {
          stopPreview();
          notify('无法播放视频：' + errMsg(err));
        }
      });
    return true;
  }

  // ---------- navigation ----------
  function selectCard(uid, opts) {
    opts = opts || {};
    const r = findRally(uid);
    if (!r) return;
    const v = refs.video;
    if (!opts.keepPreview) {
      stopPreview();
      v.pause();
    }
    state.adding = false;
    state.currentUid = uid;
    if (opts.seek !== false) {
      const [cs] = clipRange(r);
      seekTo(cs, !!opts.keepPreview);
    }
    render();
    if (opts.scroll) {
      const c = cardMap.get(uid);
      if (c && c.el.scrollIntoView)
        try {
          c.el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        } catch (e) {}
    }
  }
  function moveSelection(delta) {
    const vis = visibleList();
    if (!vis.length) return;
    let pos = vis.findIndex((x) => x.r.uid === state.currentUid);
    if (pos < 0) pos = delta > 0 ? 0 : vis.length - 1;
    else pos = clampRally(pos + delta, 0, vis.length - 1);
    selectCard(vis[pos].r.uid, { seek: true, scroll: true });
  }
  function stepFrame(delta) {
    if (!refs) return;
    stopPreview();
    const v = refs.video;
    v.pause();
    const f = Math.round((v.currentTime || 0) * fps()) + delta;
    seekTo(f / fps(), false);
  }

  // ---------- editing ----------
  function setBoundary(which, time = refs.video.currentTime) {
    const r = current();
    if (!r || !Number.isFinite(time)) return;
    pauseAndStop();
    if (which === 'start' ? time > r.end - MIN_RALLY_LEN + 1e-6 : time < r.start + MIN_RALLY_LEN - 1e-6)
      return notify(`回合至少需要 ${MIN_RALLY_LEN} 秒`);
    const range = proposedRange(r, which, time, editLimits(state.rallies, r, totalDuration()));
    applyRange(r, range);
    seekTo(current()[which], false);
  }
  function nudge(code) {
    const r = current();
    if (!r) return;
    const which = code.startsWith('start') ? 'start' : 'end';
    setBoundary(which, r[which] + (code.endsWith('+') ? 0.1 : -0.1));
  }
  function splitRally() {
    const r = current();
    if (!r) return;
    pauseAndStop();
    const t = round3(Number(refs.video.currentTime));
    if (!(t - r.start >= MIN_RALLY_LEN - 1e-6 && r.end - t >= MIN_RALLY_LEN - 1e-6))
      return notify(`请在回合内选择拆分位置（两侧至少 ${MIN_RALLY_LEN} 秒）`);
    const idx = state.rallies.indexOf(r);
    const used = new Set(state.rallies.map((x) => x.uid));
    pushHistory();
    const second = clone(r);
    second.uid = genUid(used);
    second.start = t;
    second.edited = true;
    r.end = t;
    r.edited = true;
    r.winner = '';
    if (r.land && Number(r.land[0]) / fps() < t) {
      second.land = null;
      second.verified = false;
    } else {
      r.land = null;
      r.verified = false;
    }
    clearOutsideLanding(r, fps());
    clearOutsideLanding(second, fps());
    r.fallback = second.fallback = false;
    state.rallies.splice(idx + 1, 0, second);
    if (!matchesFilter(r) || !matchesFilter(second)) state.filter = 'all';
    editSeq++;
    ensureCurrentVisible();
    if (!visibleList().some((x) => x.r.uid === r.uid) && visibleList().some((x) => x.r.uid === second.uid))
      state.currentUid = second.uid;
    render();
    scheduleSave();
  }
  function mergeDown() {
    const r = current();
    if (!r) return;
    const idx = state.rallies.indexOf(r);
    if (idx >= state.rallies.length - 1)
      return notify('已是最后一个回合，无法合并下段');
    pauseAndStop();
    pushHistory();
    const next = state.rallies[idx + 1];
    const merged = Object.assign({}, next, {
      uid: r.uid,
      start: r.start,
      end: next.end,
      selected: !!(r.selected || next.selected),
      edited: true,
      winner: next.winner || '',
      land: next.land || null,
      verified: !!next.verified,
    });
    state.rallies.splice(idx, 2, merged);
    clearOutsideLanding(merged, fps());
    if (!matchesFilter(merged)) state.filter = 'all';
    editSeq++;
    ensureCurrentVisible();
    render();
    scheduleSave();
  }
  function addRally() {
    pauseAndStop();
    state.adding = !state.adding;
    render();
  }
  function addAt(t) {
    const dur = totalDuration();
    for (const r of state.rallies) {
      if (t > Number(r.start) + 1e-6 && t < Number(r.end) - 1e-6)
        return notify('当前位置已在回合内，请移到回合间隙再新增');
    }
    const idx = state.rallies.findIndex((r) => Number(r.start) > t + 1e-6);
    const insertAt = idx < 0 ? state.rallies.length : idx;
    const prev = state.rallies[insertAt - 1];
    const next = state.rallies[insertAt];
    const gapStart = prev ? Math.max(Number(prev.end) || 0, 0) : 0;
    const gapEnd = next ? Math.min(Number(next.start) || 0, dur) : dur;
    const start = clampRally(round3(t), gapStart, Math.max(gapStart, gapEnd - MIN_RALLY_LEN));
    const end = Math.min(gapEnd, round3(start + 5));
    if (!(end - start >= MIN_RALLY_LEN - 1e-6)) {
      if (gapEnd - gapStart >= MIN_RALLY_LEN) {
        // Playhead is too close to the gap edge; use the gap start.
        const s2 = gapStart;
        const e2 = Math.min(gapEnd, round3(s2 + 5));
        if (e2 - s2 >= MIN_RALLY_LEN - 1e-6) return insertNew(s2, e2, insertAt);
      }
      return notify('此处没有足够间隙新增回合');
    }
    insertNew(start, end, insertAt);
  }
  function insertNew(start, end, insertAt) {
    pushHistory();
    const used = new Set(state.rallies.map((x) => x.uid));
    const r = {
      uid: genUid(used),
      selected: true,
      edited: true,
      start,
      end,
      land: null,
      winner: '',
      verified: false,
    };
    state.rallies.splice(insertAt, 0, r);
    if (!matchesFilter(r)) state.filter = 'all';
    state.adding = false;
    seekTo(start, false);
    state.currentUid = r.uid;
    editSeq++;
    render();
    scheduleSave();
    notify('已手动新增回合');
  }
  function matchesFilter(r) {
    if (state.filter === 'all') return true;
    if (state.filter === 'selected') return r.selected;
    return DUR_FILTERS.find(([key]) => key === state.filter)[2](rallyLen(r));
  }
  function undo() {
    state.adding = false;
    if (!state.undo.length) return notify('没有可撤销的操作');
    if (!refs) return;
    pauseAndStop();
    const snap = state.undo.pop();
    state.rallies = snap.rallies;
    state.currentUid =
      snap.currentUid && state.rallies.some((r) => r.uid === snap.currentUid)
        ? snap.currentUid
        : null;
    editSeq++;
    ensureCurrentVisible();
    render();
    scheduleSave();
  }
  function onCheck(uid, checked) {
    const r = findRally(uid);
    if (!r) return;
    checked = !!checked;
    if (!!r.selected === checked) return;
    pushHistory();
    r.selected = checked;
    r.reviewed = true;
    ensureCurrentVisible();
    persist();
  }
  function batchSelect(checked) {
    const visible = visibleList();
    if (!visible.length) return;
    pushHistory();
    for (const { r } of visible) r.selected = checked;
    ensureCurrentVisible();
    persist();
  }
  function setDurationFilter(key) {
    state.adding = false;
    state.filter = key;
    pauseAndStop();
    ensureCurrentVisible();
    if (current()) seekTo(clipRange(current())[0], false);
    refs.cards.scrollTop = 0;
    render();
  }

  // ---------- pointer editing on timeline ----------
  function timeFromClientX(clientX) {
    const rect = refs.track.getBoundingClientRect();
    const dur = totalDuration();
    const ratio = rect.width > 0 ? clampRally((clientX - rect.left) / rect.width, 0, 1) : 0;
    return clampRally(windowStart + ratio * windowLength, 0, dur);
  }
  function attachDrag() {
    window.addEventListener('pointermove', onWinPointerMove, { passive: false });
    window.addEventListener('pointerup', onWinPointerUp);
    window.addEventListener('pointercancel', onWinPointerCancel);
    window.addEventListener('blur', onWinPointerCancel);
  }
  function detachDrag() {
    window.removeEventListener('pointermove', onWinPointerMove);
    window.removeEventListener('pointerup', onWinPointerUp);
    window.removeEventListener('pointercancel', onWinPointerCancel);
    window.removeEventListener('blur', onWinPointerCancel);
  }
  function onTrackPointerDown(e) {
    if (!refs || (e.button !== undefined && e.button !== 0)) return;
    if (state.drag || state.busy) return;
    const r = current();
    const el = e.target.closest ? e.target.closest('[data-drag]') : null;
    let mode = el ? el.dataset.drag : 'seek';
    if (mode !== 'seek' && !r) mode = 'seek';
    const t0 = timeFromClientX(e.clientX);
    if (state.adding) return addAt(t0);
    if (mode === 'seek') {
      pauseAndStop();
      seekTo(t0, false);
      state.drag = { mode: 'seek', pointerId: e.pointerId, moved: false };
      attachDrag();
      if (refs.track.setPointerCapture) {
        try {
          refs.track.setPointerCapture(e.pointerId);
        } catch (err) {}
      }
      e.preventDefault();
      return;
    }
    pauseAndStop();
    state.drag = {
      mode,
      uid: r.uid,
      pointerId: e.pointerId,
      startT: t0,
      originalTime: refs.video.currentTime,
      limits: editLimits(state.rallies, r, totalDuration()),
      clientX: null,
      preview: null,
      edgeSince: 0,
      edgeDirection: 0,
    };
    attachDrag();
    if (refs.track.setPointerCapture) {
      try {
        refs.track.setPointerCapture(e.pointerId);
      } catch (err) {}
    }
    e.preventDefault();
  }
  function onWinPointerMove(e) {
    const d = state.drag;
    if (!d) return;
    if (d.pointerId !== undefined && e.pointerId !== undefined && d.pointerId !== e.pointerId)
      return;
    if (e.cancelable) e.preventDefault();
    const t = timeFromClientX(e.clientX);
    if (d.mode === 'seek') {
      d.moved = true;
      try {
        refs.video.currentTime = t;
      } catch (err) {}
      updatePlayheadUi(t);
      return;
    }
    d.clientX = e.clientX;
    applyDragTime(t);
  }
  function onWinPointerUp(e) {
    const d = state.drag;
    if (!d) return;
    if (d.pointerId !== undefined && e.pointerId !== undefined && d.pointerId !== e.pointerId)
      return;
    if (d.preview && e.clientX !== d.clientX) applyDragTime(timeFromClientX(e.clientX));
    finishDrag(false);
  }
  function onWinPointerCancel(e) {
    const d = state.drag;
    if (!d) return;
    if (d.pointerId !== undefined && e.pointerId !== undefined && d.pointerId !== e.pointerId)
      return;
    finishDrag(true);
  }
  function applyDragTime(t) {
    const d = state.drag, r = current();
    if (!r || d.uid !== r.uid) return finishDrag(true);
    const offset = t - d.startT;
    let value = d.mode === 'move' ? round3(offset) : r[d.mode] + round3(offset);
    if (d.mode === 'start' && t === 0) value = 0;
    if (d.mode === 'end' && t === totalDuration()) value = t;
    const range = proposedRange(r, d.mode, value, d.limits);
    if (d.preview && d.preview.start === range.start && d.preview.end === range.end && d.preview.hit === range.hit) return;
    const initial = !d.preview;
    d.preview = range;
    if (initial) drawBands();
    updateRangeDom();
    seekTo(d.mode === 'end' ? range.end : range.start, false);
  }

  function panDrag(d) {
    if (d.preview.hit) {
      d.edgeDirection = 0;
      return;
    }
    const rect = refs.track.getBoundingClientRect();
    const edge = Math.min(32, rect.width * 0.08);
    const speed = clampRally((d.clientX - rect.right + edge) / edge, 0, 1)
      - clampRally((rect.left + edge - d.clientX) / edge, 0, 1);
    const now = performance.now();
    // A quick visit to the edge should not shift the timeline under the pointer.
    if (Math.sign(speed) !== d.edgeDirection) {
      d.edgeDirection = Math.sign(speed);
      d.edgeSince = now;
    }
    if (!speed || now - d.edgeSince < 180) return;
    if ((d.mode === 'start' && speed > 0) || (d.mode === 'end' && speed < 0)) return;
    const dt = Math.min(50, now - (d.lastScroll ?? now)) / 1000;
    d.lastScroll = now;
    const next = clampRally(windowStart + speed * dt * windowLength * 0.45, 0, totalDuration() - windowLength);
    if (next === windowStart) return;
    windowStart = next;
    drawBands();
    applyDragTime(timeFromClientX(d.clientX));
    updateRangeDom();
  }
  function finishDrag(cancel) {
    const d = state.drag;
    state.drag = null;
    detachDrag();
    if (d && d.pointerId !== undefined && refs && refs.track.releasePointerCapture) {
      try {
        refs.track.releasePointerCapture(d.pointerId);
      } catch (e) {}
    }
    if (!d) return;
    const r = current();
    if (cancel && d.originalTime !== undefined) seekTo(d.originalTime, false);
    if (!cancel && r && d.uid === r.uid) {
      if (d.preview) applyRange(r, d.preview);
      else if (d.mode === 'move') seekTo(d.startT, false);
    }
    renderTimeline();
  }

  // ---------- host actions ----------
  function resetForId(curId, d) {
    if (refs) {
      if (state.drag) finishDrag(true);
      stopPreview();
      try {
        refs.video.pause();
      } catch (e) {}
      if (thumbObserver) {
        for (const c of cardMap.values()) thumbObserver.unobserve(c.thumb);
      }
      for (const c of cardMap.values()) c.el.remove();
      cardMap.clear();
    }
    state.id = curId;
    state.rallies = normalizeList(d.rallies);
    state.undo = [];
    state.currentUid = null;
    state.filter = 'ge15';
    state.adding = false;
    state.speed = 1;
    state.loop = false;
    state.previewing = false;
    state.exportOpen = false;
    state.pendingSeek = null;
    state.mediaSrc = '';
    state.denoise = false;
    state.denoiseBusy = false;
    state.exportDenoise = false;
    editSeq++;
    savedSeq = editSeq;
    pendingSave = false;
    saveError = null;
    ensureCurrentVisible();
    const r = current();
    state.pendingSeek = r ? clipRange(r)[0] : 0;
  }
  function sameCore(a, b) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) {
      const x = a[i],
        y = b[i];
      if (
        x.uid !== y.uid ||
        !!x.selected !== !!y.selected ||
        JSON.stringify(x.identity) !== JSON.stringify(y.identity) ||
        !!x.reviewed !== !!y.reviewed ||
        !!x.edited !== !!y.edited ||
        Number(x.start) !== Number(y.start) ||
        Number(x.end) !== Number(y.end) ||
        (x.winner == null ? '' : x.winner) !== (y.winner == null ? '' : y.winner) ||
        !!x.verified !== !!y.verified ||
        !!x.fallback !== !!y.fallback ||
        (x.anomaly || '') !== (y.anomaly || '') ||
        (x.suggestion || '') !== (y.suggestion || '') ||
        JSON.stringify(x.land || null) !== JSON.stringify(y.land || null)
      )
        return false;
    }
    return true;
  }
  function syncFromData(d) {
    const incoming = normalizeList(d.rallies);
    if (sameCore(incoming, state.rallies)) return;
    state.rallies = incoming;
    state.undo = [];
    ensureCurrentVisible();
  }
  function syncVideoSource() {
    // The review player may have switched to the original for close inspection.
    const src = `/${state.id}/${state.denoise ? 'video-denoised' : 'video'}.mp4`;
    const v = refs.video;
    if (state.mediaSrc === src) return;
    state.mediaSrc = src;
    try {
      v.src = src;
      v.load();
    } catch (e) {}
  }
  function liveTime(v) {
    try {
      return Number.isFinite(v.currentTime) ? v.currentTime : state.pendingSeek ?? 0;
    } catch (e) {
      return state.pendingSeek ?? 0;
    }
  }
  async function toggleDenoise() {
    if (!refs || state.denoiseBusy) return;
    const v = refs.video;
    const wasPlaying = !v.paused && !v.ended;
    const time = liveTime(v);
    const rate = state.speed;
    const next = !state.denoise;
    state.denoiseBusy = true;
    renderTransport();
    try {
      if (next) {
        const res = await fetch(`/${state.id}/audio-denoise?original=0`, {
          headers: { 'X-Shuttle': '1' },
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw Error(err.error || '生成降噪音轨失败');
        }
      }
      state.denoise = next;
      state.mediaSrc = '';
      let onError;
      const restorePosition = () => {
        try {
          v.currentTime = clampRally(time, 0, totalDuration());
        } catch (e) {
          state.pendingSeek = time;
        }
        v.playbackRate = rate;
        if (wasPlaying) {
          const p = v.play();
          if (p && p.catch) p.catch((err) => {
            if (state.visible) notify('无法播放声音：' + errMsg(err));
          });
        }
        renderTransport();
      };
      const onMetadata = () => {
        v.removeEventListener('loadedmetadata', onMetadata);
        v.removeEventListener('error', onError);
        restorePosition();
      };
      v.addEventListener('loadedmetadata', onMetadata);
      onError = () => {
        v.removeEventListener('loadedmetadata', onMetadata);
        state.denoise = false;
        state.denoiseBusy = false;
        state.mediaSrc = '';
        notify('无法加载降噪音轨，已恢复原声');
        v.addEventListener('loadedmetadata', restorePosition, { once: true });
        syncVideoSource();
        renderTransport();
      };
      v.addEventListener('error', onError, { once: true });
      const src = `/${state.id}/${state.denoise ? 'video-denoised' : 'video'}.mp4`;
      state.mediaSrc = src;
      v.src = src;
      v.load();
      notify(next ? '已切换为降噪声音' : '已切换为原声音');
    } catch (err) {
      notify(errMsg(err));
    } finally {
      state.denoiseBusy = false;
      renderTransport();
    }
  }
  function show() {
    ensureDom();
    const d = data;
    if (!d || !Array.isArray(d.rallies)) return;
    const curId = id;
    const same = state.id !== null && state.id === curId;
    const pending = hasPendingSave();
    if (state.drag) finishDrag(true);
    section.hidden = false;
    state.visible = true;
    if (!same) resetForId(curId, d);
    else if (!pending) syncFromData(d);
    refs.media.textContent = data.size ? `${mediaDescription()} · ${+data.fps.toFixed(3)} fps` : '';
    syncVideoSource();
    if (state.pendingSeek != null && refs.video.readyState >= 1) {
      const t = state.pendingSeek;
      state.pendingSeek = null;
      try {
        refs.video.currentTime = clampRally(t, 0, totalDuration());
      } catch (e) {}
    }
    try {
      refs.video.playbackRate = state.speed;
    } catch (e) {}
    render();
    startRaf();
  }
  function hide() {
    if (state.drag) finishDrag(true);
    if (!refs) {
      const sec = document.getElementById('selection');
      if (sec) sec.hidden = true;
      state.visible = false;
      return;
    }
    state.visible = false;
    state.adding = false;
    stopRaf();
    stopPreview();
    try {
      refs.video.pause();
    } catch (e) {}
    state.exportOpen = false;
    section.hidden = true;
  }
  async function withBusy(task) {
    if (state.busy) return;
    state.busy = true;
    renderHead();
    syncButtons();
    try {
      await task();
    } catch (err) {
      notify(errMsg(err));
    } finally {
      state.busy = false;
      renderHead();
      syncButtons();
    }
  }
  function addToCollection() {
    if (state.busy) return;
    withBusy(async () => {
      const ok = await flush();
      if (!ok) throw new Error('仍有修改未保存成功，请重试保存');
      const chosen = state.rallies.filter((r) => r.selected);
      if (!chosen.length) throw new Error('请先勾选要加入合集的回合');
      const fn = window.collectionUI && window.collectionUI.addRallies;
      if (typeof fn !== 'function') throw new Error('合集接口不可用');
      await fn(state.id, (typeof data !== 'undefined' && data.name) || state.id, chosen.map((r) => ({
        project: state.id,
        rally: r.uid,
        aliases: [],
      })));
      notify(`已加入合集：${chosen.length} 个回合`);
    });
  }
  function doConfirm() {
    if (state.busy) return;
    withBusy(async () => {
      const ok = await flush();
      if (!ok) throw new Error('仍有修改未保存成功，请重试保存');
      const fn = window.confirmSelection;
      if (typeof fn !== 'function') throw new Error('确认接口不可用');
      await fn();
    });
  }
  function openExport() {
    const st = selectedStats();
    if (!st.count) {
      notify('请先勾选要导出的回合');
      return;
    }
    pauseAndStop();
    state.exportDenoise = state.denoise;
    state.exportOpen = true;
    renderHead();
  }
  function doExport() {
    if (state.busy) return;
    if (!selectedStats().count) {
      notify('请先勾选要导出的回合');
      state.exportOpen = false;
      renderHead();
      return;
    }
    withBusy(async () => {
      const ok = await flush();
      if (!ok) throw new Error('仍有修改未保存成功，请重试保存');
      const fn = window.exportSelection;
      if (typeof fn !== 'function') throw new Error('导出接口不可用');
      await fn(state.exportDenoise);
      state.exportOpen = false;
    });
  }

  // ---------- keyboard ----------
  function key(e) {
    if (!state.visible || !refs || section.hidden) return false;
    if (state.drag && e?.key === 'Escape') {
      finishDrag(true);
      return true;
    }
    if (!e || e.isComposing || state.drag || state.busy) return false;
    if (document.querySelector('dialog[open]')) return false;
    const t = e.target;
    if (
      t &&
      t.closest &&
      t.closest(
        'select, textarea, [contenteditable=""], [contenteditable="true"], ' +
          'input:not([type=checkbox]):not([type=radio]):not([type=button])',
      )
    )
      return false;
    const k = (e.key || '').toLowerCase();
    if (state.adding) {
      if (k === 'escape') addRally();
      return false;
    }
    const ctrl = e.ctrlKey || e.metaKey;
    if (ctrl) {
      if (k === 'z' && !e.shiftKey && !e.altKey) {
        if (!e.repeat) undo();
        e.preventDefault();
        return true;
      }
      return false;
    }
    if (e.altKey || (k === ' ' && t?.matches?.('button:focus-visible, input, summary'))) return false;
    let handled = true;
    switch (k) {
      case 'i':
        if (!e.repeat) setBoundary('start');
        break;
      case 'o':
        if (!e.repeat) setBoundary('end');
        break;
      case 's':
        if (!e.repeat && current()) onCheck(current().uid, !current().selected);
        break;
      case 'r':
        if (!e.repeat) toggleLoop();
        break;
      case ' ':
      case 'spacebar':
        if (!e.repeat) togglePlay();
        break;
      case 'arrowleft':
        stepFrame(-1);
        break;
      case 'arrowright':
        stepFrame(1);
        break;
      case 'arrowup':
        if (!e.repeat) moveSelection(-1);
        break;
      case 'arrowdown':
        if (!e.repeat) moveSelection(1);
        break;
      default:
        handled = false;
    }
    if (handled) {
      e.preventDefault();
      return true;
    }
    return false;
  }

  window.selectionUI = {
    show,
    hide,
    key,
    flush,
  };
})();
