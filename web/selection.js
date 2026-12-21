'use strict';
// Independent rally selection page. Loaded before app.js; exposes window.selectionUI.
(() => {
  const MIN_LEN = 0.2;
  const HISTORY_MAX = 60;
  const UID_RE = /^[A-Za-z0-9_-]{1,64}$/;
  const DUR_FILTERS = [
    ['all', '全部', () => true],
    ['lt10', '<10', (d) => d < 10],
    ['ge10', '10s+', (d) => d >= 10],
    ['10-15', '10-15', (d) => d >= 10 && d < 15],
    ['15-20', '15-20', (d) => d >= 15 && d < 20],
    ['20-30', '20-30', (d) => d >= 20 && d < 30],
    ['ge30', '30s+', (d) => d >= 30],
  ];
  const STATUS_FILTERS = [
    ['all', '全部'],
    ['selected', '已选'],
    ['pending', '待确认'],
    ['anomaly', '疑似异常'],
  ];

  let section = null;
  let refs = null;
  const state = {
    id: null,
    visible: false,
    rallies: [],
    initialSelected: new Map(),
    undo: [],
    currentUid: null,
    filter: 'ge10',
    sort: 'orig',
    status: 'all',
    loop: false,
    previewing: false,
    exportOpen: false,
    busy: false,
    drag: null,
    pendingSeek: null,
    guardUntil: 0,
    mediaSrc: '',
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
  const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));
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
  const isPending = (r) => !r.edited && !r.reviewed;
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
    if (!['', '?', 'A', 'B', '-'].includes(r.winner == null ? '' : r.winner))
      return '得分方无效';
    return '';
  }
  function visibleList() {
    const matcher = (DUR_FILTERS.find((f) => f[0] === state.filter) || DUR_FILTERS[2])[2];
    const items = [];
    state.rallies.forEach((r, i) => {
      const d = rallyLen(r);
      if (!matcher(d)) return;
      if (state.status === 'selected' && !r.selected) return;
      if (state.status === 'pending' && !isPending(r)) return;
      if (state.status === 'anomaly' && !anomalyReason(r, i)) return;
      items.push({ r, i });
    });
    if (state.sort === 'asc')
      items.sort((a, b) => rallyLen(a.r) - rallyLen(b.r) || a.i - b.i);
    else if (state.sort === 'desc')
      items.sort((a, b) => rallyLen(b.r) - rallyLen(a.r) || a.i - b.i);
    return items;
  }
  function ensureCurrentVisible() {
    const vis = visibleList();
    if (!vis.some((x) => x.r.uid === state.currentUid))
      state.currentUid = vis.length ? vis[0].r.uid : null;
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
  function statusCounts() {
    let selected = 0,
      pending = 0,
      anomaly = 0;
    state.rallies.forEach((r, i) => {
      if (r.selected) selected++;
      if (isPending(r)) pending++;
      if (anomalyReason(r, i)) anomaly++;
    });
    return { all: state.rallies.length, selected, pending, anomaly };
  }
  function plainRallies() {
    return state.rallies.map((r) => clone(r));
  }
  function boundsFor(index, r) {
    const prev = state.rallies[index - 1];
    const next = state.rallies[index + 1];
    return {
      minStart: prev ? Math.max(0, Number(prev.end) || 0) : 0,
      maxEnd: next ? Math.min(totalDuration(), Number(next.start) || 0) : totalDuration(),
    };
  }
  function dropLand(r) {
    if (!r.land) return;
    const at = Array.isArray(r.land) ? Number(r.land[0]) / fps() : NaN;
    if (!Number.isFinite(at) || at < r.start - 1e-6 || at > r.end + 1e-6) {
      r.land = null;
      r.verified = false;
    }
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
    if (current()?.edited && state.status === 'pending') state.status = 'all';
    render();
    scheduleSave();
  }

  // ---------- DOM construction ----------
  const TEMPLATE = `
    <div class="sel-head">
      <div class="sel-heading">
        <h2>回合筛选</h2>
        <span class="sel-summary" data-ref="summary"></span>
      </div>
      <div class="sel-space"></div>
      <span class="sel-save" data-ref="saveStatus">已保存</span>
      <button type="button" class="sel-btn" data-act="retry" hidden>重试保存</button>
      <button type="button" class="sel-btn" data-act="export">导出已选</button>
      <button type="button" class="sel-btn lime" data-act="confirm">确认选择，进入球路分析 →</button>
    </div>
    <div class="sel-exportbar" data-ref="exportBar" hidden>
      <span data-ref="exportText"></span>
      <div class="sel-space"></div>
      <button type="button" class="sel-btn lime" data-act="exportGo">确认导出</button>
      <button type="button" class="sel-btn" data-act="exportCancel">取消</button>
    </div>
    <div class="sel-body">
      <div class="sel-player">
        <div class="sel-stage">
          <video class="sel-video" data-ref="video" playsinline preload="metadata"></video>
          <span class="sel-stage-badge" data-ref="badge"></span>
        </div>
        <div class="sel-transport">
          <button type="button" class="sel-btn" data-act="prev" title="上一回合 ↑">❮</button>
          <button type="button" class="sel-btn" data-act="frame-" title="上一帧 ←">◂</button>
          <button type="button" class="sel-btn lime" data-act="play" title="播放 / 暂停 空格">▶</button>
          <button type="button" class="sel-btn" data-act="frame+" title="下一帧 →">▸</button>
          <button type="button" class="sel-btn" data-act="next" title="下一回合 ↓">❯</button>
          <span class="sel-time" data-ref="time">00:00.00 / 00:00.00</span>
          <div class="sel-space"></div>
          <select data-ref="speed" aria-label="播放倍速" title="播放倍速">
            <option value="0.25">0.25×</option>
            <option value="0.5">0.5×</option>
            <option value="1" selected>1.0×</option>
            <option value="1.5">1.5×</option>
            <option value="2">2.0×</option>
          </select>
          <button type="button" class="sel-btn" data-act="loop" title="回合循环 r">循环</button>
          <button type="button" class="sel-btn" data-act="preview" title="按顺序连续播放已选回合">连续预览已选</button>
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
            <label><input type="checkbox" data-ref="overview">原片全轴</label>
            <span data-ref="curInfo"></span>
            <span data-ref="rangeInfo"></span>
          </div>
        </div>
        <div class="sel-edit">
          <div class="sel-editgroup">
            <span class="sel-label">设起止</span>
            <button type="button" class="sel-btn" data-act="setStart" title="将当前位置设为起点 i">起点 = 当前 [i]</button>
            <button type="button" class="sel-btn" data-act="setEnd" title="将当前位置设为终点 o">终点 = 当前 [o]</button>
          </div>
          <div class="sel-editgroup">
            <select data-adjust aria-label="微调幅度"><option value="0.1">0.1 秒</option><option value="0.5">0.5 秒</option><option value="1">1 秒</option></select>
            <button type="button" class="sel-btn" data-nudge="start-" title="起点提前">起 −</button>
            <button type="button" class="sel-btn" data-nudge="start+" title="起点延后">起 +</button>
            <button type="button" class="sel-btn" data-nudge="end-" title="终点提前">终 −</button>
            <button type="button" class="sel-btn" data-nudge="end+" title="终点延后">终 +</button>
          </div>
          <div class="sel-editgroup">
            <button type="button" class="sel-btn" data-nudge="move-">整体前移</button>
            <button type="button" class="sel-btn" data-nudge="move+">整体后移</button>
            <button type="button" class="sel-btn" data-act="split" title="在当前位置拆分当前回合">拆分</button>
            <button type="button" class="sel-btn" data-act="merge" title="合并下一段到当前回合">合并下段</button>
            <button type="button" class="sel-btn" data-act="add" title="在当前位置的间隙手动新增回合">手动新增</button>
            <button type="button" class="sel-btn" data-act="undo" title="撤销 Ctrl+Z">撤销</button>
          </div>
        </div>
        <div class="sel-keys">
          快捷键：i 设起点 · o 设终点 · s 勾选 · r 循环 · 空格 播放/暂停 · ← → 逐帧 · ↑ ↓ 切换回合 · Ctrl+Z 撤销
        </div>
      </div>
      <div class="sel-side">
        <div class="sel-filters">
          <div class="sel-chips" data-ref="durChips"></div>
          <div class="sel-chips" data-ref="statusChips"></div>
          <div class="sel-sortrow">
            <select data-ref="sort" aria-label="按时长排序">
              <option value="orig">原始顺序</option>
              <option value="asc">时长从短到长</option>
              <option value="desc">时长从长到短</option>
            </select>
            <div class="sel-space"></div>
            <small data-ref="visibleCount"></small>
          </div>
        </div>
        <div class="sel-batch">
          <button type="button" class="sel-btn" data-act="selectAll" title="勾选当前列表中的全部回合">全选</button>
          <button type="button" class="sel-btn" data-act="invert" title="反选当前列表中的回合">反选</button>
          <button type="button" class="sel-btn" data-act="clear" title="清空全部勾选">清空</button>
          <button type="button" class="sel-btn" data-act="restore" title="恢复为进入时的勾选">恢复</button>
          <div class="sel-space"></div>
          <small data-ref="batchInfo"></small>
        </div>
        <div class="sel-cards" data-ref="cards" aria-label="回合卡片列表"></div>
        <div class="sel-empty" data-ref="empty" hidden>当前筛选条件下没有回合</div>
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
      saveStatus: q('saveStatus'),
      exportBar: q('exportBar'),
      exportText: q('exportText'),
      video: q('video'),
      badge: q('badge'),
      time: q('time'),
      speed: q('speed'),
      track: q('track'),
      overview: q('overview'),
      bands: q('bands'),
      pad: q('pad'),
      range: q('range'),
      playhead: q('playhead'),
      curInfo: q('curInfo'),
      rangeInfo: q('rangeInfo'),
      durChips: q('durChips'),
      statusChips: q('statusChips'),
      sort: q('sort'),
      visibleCount: q('visibleCount'),
      cards: q('cards'),
      batchInfo: q('batchInfo'),
      empty: q('empty'),
      act,
      _lastTimeText: '',
    };
    refs.overview.onchange = renderTimeline;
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
    refs.statusChips.replaceChildren(
      ...STATUS_FILTERS.map(([key, label]) => mk('status', key, label)),
    );
  }

  function bindStaticEvents() {
    const v = refs.video;
    v.addEventListener('play', () => renderTransport());
    v.addEventListener('pause', () => renderTransport());
    v.addEventListener('ended', onEnded);
    v.addEventListener('seeked', () => {
      state.guardUntil = 0;
    });
    v.addEventListener('error', () => {
      if (state.visible) notify('无法解码回放，请检查浏览器是否支持 H.264/AAC 格式的 MP4');
    });
    v.addEventListener('loadedmetadata', () => {
      if (state.visible && state.pendingSeek != null) {
        const t = state.pendingSeek;
        state.pendingSeek = null;
        try {
          v.currentTime = clamp(t, 0, totalDuration());
        } catch (e) {}
      }
      updatePlayheadUi(v.currentTime || 0);
      renderTransport();
    });
    section.addEventListener('click', onSectionClick);
    refs.sort.addEventListener('change', () => {
      state.sort = refs.sort.value;
      pauseAndStop();
      ensureCurrentVisible();
      refs.cards.scrollTop = 0;
      render();
    });    refs.speed.addEventListener('change', () => {
      const rate = Number(refs.speed.value) || 1;
      state.speed = rate;
      try {
        refs.video.playbackRate = rate;
      } catch (e) {}
    });
    refs.track.addEventListener('pointerdown', onTrackPointerDown);
  }

  function onSectionClick(e) {
    const target = e.target;
    if (!target || !target.closest) return;
    const chip = target.closest('[data-dur],[data-status]');
    if (chip && section.contains(chip)) {
      if (chip.dataset.dur !== undefined) setDurationFilter(chip.dataset.dur);
      else setStatusFilter(chip.dataset.status);
      return;
    }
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
      case 'frame-':
        stepFrame(-1);
        break;
      case 'frame+':
        stepFrame(1);
        break;
      case 'play':
        togglePlay();
        break;
      case 'loop':
        toggleLoop();
        break;
      case 'preview':
        togglePreview();
        break;
      case 'setStart':
        setBoundary('start');
        break;
      case 'setEnd':
        setBoundary('end');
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
      case 'selectAll':
        batchSelect('all');
        break;
      case 'invert':
        batchSelect('invert');
        break;
      case 'clear':
        batchSelect('clear');
        break;
      case 'restore':
        batchSelect('restore');
        break;
      case 'confirm':
        doConfirm();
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
    const sc = statusCounts();
    const st = selectedStats();
    const pad = padding();
    refs.summary.textContent =
      `共 ${sc.all} 回合 · 已选 ${st.count} 回合 · ` +
      (pad
        ? `已选时长 ${st.clip.toFixed(1)} s（含前后各 ${pad} s 余量；对抗 ${st.actual.toFixed(1)} s）`
        : `已选时长 ${st.actual.toFixed(1)} s`) +
      ` · 待确认 ${sc.pending} · 疑似异常 ${sc.anomaly}`;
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
    if (refs.act.export) refs.act.export.disabled = state.busy || !st.count;
    if (refs.act.exportGo) refs.act.exportGo.disabled = state.busy;
    if (refs.exportBar) refs.exportBar.hidden = !state.exportOpen;
    if (state.exportOpen && refs.exportText) {
      refs.exportText.textContent =
        `确认导出已选 ${st.count} 个回合？对抗时长 ${st.actual.toFixed(1)} s，` +
        (pad
          ? `含前后各 ${pad} s 剪辑余量共 ${st.clip.toFixed(1)} s。`
          : `无剪辑余量，共 ${st.clip.toFixed(1)} s。`);
    }
  }

  function renderChips() {
    if (!refs) return;
    const sc = statusCounts();
    refs.durChips.querySelectorAll('[data-dur]').forEach((b) => {
      const f = DUR_FILTERS.find((x) => x[0] === b.dataset.dur);
      const on = state.filter === b.dataset.dur;
      b.classList.toggle('sel-on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      if (f) {
        let n = 0;
        for (const r of state.rallies) if (f[2](rallyLen(r))) n++;
        b.textContent = `${f[1]}${['all', 'ge10', 'ge30'].includes(f[0]) ? '' : 's'} · ${n}`;
        b.title = `${f[1]}：${n} 个回合${b.dataset.dur === 'ge10' ? '（默认）' : ''}`;
      }
    });
    refs.statusChips.querySelectorAll('[data-status]').forEach((b) => {
      const k = b.dataset.status;
      const on = state.status === k;
      b.classList.toggle('sel-on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
      const n =
        k === 'all'
          ? sc.all
          : k === 'selected'
            ? sc.selected
            : k === 'pending'
              ? sc.pending
              : sc.anomaly;
      b.title = `${b.textContent}：${n} 个回合`;
    });
    refs.sort.value = state.sort;
  }

  function makeCard(uid) {
    const el = document.createElement('article');
    el.className = 'sel-card';
    el.dataset.uid = uid;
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
    return clamp(Number.isFinite(n) ? n : 0, 0, max);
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
    const pending = isPending(r);
    c.el.classList.toggle('sel-selected', selected);
    c.el.classList.toggle('active', r.uid === state.currentUid);
    c.el.classList.toggle('pending', pending);
    c.el.classList.toggle('anomaly', !!reason);
    c.chk.checked = selected;
    c.chk.setAttribute('aria-label', `勾选回合 ${i + 1}`);
    c.num.textContent = `#${String(i + 1).padStart(2, '0')}`;
    c.dur.textContent = `${rallyLen(r).toFixed(1)} s`;
    c.times.textContent = `${clock(r.start)} – ${clock(r.end)}`;
    const badges = [];
    if (selected) badges.push(['已选', 'sel-badge selected']);
    if (pending) badges.push(['待确认', 'sel-badge pending']);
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
    refs.visibleCount.textContent = `显示 ${list.length} / ${state.rallies.length}`;
    const selected = state.rallies.reduce((n, r) => n + (r.selected ? 1 : 0), 0);
    refs.batchInfo.textContent = `已选 ${selected} 个`;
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
    const zoom = active && !refs.overview.checked;
    const dur = zoom ? Math.min(totalDuration(), rallyLen(active) + 10) : totalDuration();
    windowStart = zoom ? clamp(active.start - 5, 0, totalDuration() - dur) : 0;
    windowLength = dur;
    const nodes = state.rallies.filter((r) => r.end > windowStart && r.start < windowStart + dur).map((r) => {
      const b = document.createElement('span');
      b.className = 'sel-band' + (r.uid === state.currentUid ? ' active' : '');
      const start = Math.max(windowStart, r.start);
      b.style.left = pctValue(start - windowStart, dur);
      const w = Math.min(r.end, windowStart + dur) - start;
      b.style.width = pctValue(w, dur);
      return b;
    });
    refs.bands.replaceChildren(...nodes);
    updateRangeDom();
  }

  function updateRangeDom() {
    if (!refs) return;
    const r = current();
    const dur = windowLength;
    if (!r) {
      refs.range.hidden = true;
      refs.pad.hidden = true;
      refs.curInfo.textContent = '没有可编辑的回合';
      refs.rangeInfo.textContent = '';
      refs.badge.textContent = '';
      return;
    }
    const idx = state.rallies.indexOf(r);
    const reason = anomalyReason(r, idx);
    const [cs, ce] = clipRange(r);
    refs.range.hidden = false;
    refs.range.style.left = pctValue(r.start - windowStart, dur);
    refs.range.style.right = pctValue(Math.max(0, windowStart + dur - r.end), dur);
    const pad = padding();
    refs.pad.hidden = !(pad > 0);
    refs.pad.style.left = pctValue(cs - windowStart, dur);
    refs.pad.style.width = pctValue(Math.max(0, ce - cs), dur);
    const tags = [];
    if (r.selected) tags.push('已选');
    if (isPending(r)) tags.push('待确认');
    if (reason) tags.push('疑似异常：' + reason);
    if (r.edited) tags.push('已修改');
    refs.curInfo.textContent =
      `回合 ${idx + 1} / ${state.rallies.length} · ${rallyLen(r).toFixed(2)} s` +
      (tags.length ? ' · ' + tags.join(' · ') : '');
    refs.rangeInfo.textContent =
      `起点 ${clock(r.start)} · 终点 ${clock(r.end)}` +
      (pad > 0 ? ` · 预览 ${clock(cs)}–${clock(ce)}（含 ${pad} s 余量）` : '');
    refs.badge.textContent = `回合 ${String(idx + 1).padStart(2, '0')}`;
  }

  function renderTransport() {
    if (!refs) return;
    const v = refs.video;
    if (refs.act.play) {
      const paused = v.paused;
      refs.act.play.textContent = paused ? '▶' : 'Ⅱ';
      refs.act.play.title = paused ? '播放（空格）' : '暂停（空格）';
    }
    if (refs.act.loop) {
      refs.act.loop.classList.toggle('sel-on', state.loop);
      refs.act.loop.setAttribute('aria-pressed', state.loop ? 'true' : 'false');
      refs.act.loop.textContent = state.loop ? '循环 开' : '循环';
    }
    if (refs.act.preview) {
      refs.act.preview.classList.toggle('sel-on', state.previewing);
      refs.act.preview.setAttribute('aria-pressed', state.previewing ? 'true' : 'false');
      refs.act.preview.textContent = state.previewing ? '停止连续预览' : '连续预览已选';
    }
    const rate = v.playbackRate || state.speed || 1;
    if (refs.speed && refs.speed.value !== String(rate)) refs.speed.value = String(rate);
  }

  function setDisabled(el, disabled) {
    if (el) el.disabled = !!disabled;
  }

  function syncButtons() {
    if (!refs || !refs.act) return;
    const r = current();
    const idx = r ? state.rallies.indexOf(r) : -1;
    const vis = visibleList();
    const has = !!r;
    setDisabled(refs.act.setStart, !has);
    setDisabled(refs.act.setEnd, !has);
    setDisabled(refs.act.split, !has);
    setDisabled(refs.act.merge, !has || idx >= state.rallies.length - 1);
    setDisabled(refs.act.loop, !has);
    setDisabled(refs.act.play, !has);
    setDisabled(refs.act['frame-'], !has);
    setDisabled(refs.act['frame+'], !has);
    setDisabled(refs.act.prev, !vis.length);
    setDisabled(refs.act.next, !vis.length);
    setDisabled(refs.act.undo, !state.undo.length);
    section.querySelectorAll('[data-nudge]').forEach((b) => setDisabled(b, !has));
    setDisabled(refs.act.confirm, state.busy || !state.rallies.some((r) => r.selected));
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
    t = clamp(Number(t) || 0, 0, dur);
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
    else pos = clamp(pos + delta, 0, vis.length - 1);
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
  function setBoundary(which) {
    const r = current();
    if (!r || !refs) return;
    pauseAndStop();
    const t = Number(refs.video.currentTime);
    if (!Number.isFinite(t)) return;
    const idx = state.rallies.indexOf(r);
    const { minStart, maxEnd } = boundsFor(idx, r);
    let ns = r.start,
      ne = r.end;
    if (which === 'start') {
      if (t < minStart - 1e-6)
        return notify(`起点不能早于上一回合结束（${clock(minStart)}）`);
      if (t > r.end - MIN_LEN + 1e-6)
        return notify(`起点需早于终点至少 ${MIN_LEN} 秒`);
      ns = Math.max(minStart, round3(t));
      if (ns >= r.end - 1e-6) return notify('起点需早于终点');
    } else {
      if (t < r.start + MIN_LEN - 1e-6)
        return notify(`终点需晚于起点至少 ${MIN_LEN} 秒`);
      if (t > maxEnd + 1e-6)
        return notify(`终点不能晚于下一回合开始（${clock(maxEnd)}）`);
      ne = Math.min(maxEnd, round3(t));
      if (ne <= r.start + 1e-6) return notify('终点需晚于起点');
    }
    if (ns === r.start && ne === r.end) {
      notify(which === 'start' ? '起点已位于当前位置' : '终点已位于当前位置');
      return;
    }
    pushHistory();
    r.start = ns;
    r.end = ne;
    dropLand(r);
    r.edited = true;
    persist();
  }
  function nudge(code) {
    const r = current();
    if (!r) return;
    pauseAndStop();
    const delta = (code.endsWith('+') ? 1 : -1) * Number(section.querySelector('[data-adjust]').value);
    const what = code.startsWith('start') ? 'start' : 'end';
    const idx = state.rallies.indexOf(r);
    const { minStart, maxEnd } = boundsFor(idx, r);
    let ns = r.start,
      ne = r.end;
    if (code.startsWith('move')) {
      const shift = clamp(delta, minStart - r.start, maxEnd - r.end);
      ns += shift;
      ne += shift;
    } else if (what === 'start') ns = clamp(round3(r.start + delta), minStart, r.end - MIN_LEN);
    else ne = clamp(round3(r.end + delta), r.start + MIN_LEN, maxEnd);
    if (ns === r.start && ne === r.end) return;
    if (ne - ns < 0.1 - 1e-6) return;
    if (ns < minStart - 1e-6 || ne > maxEnd + 1e-6) return;
    pushHistory();
    r.start = ns;
    r.end = ne;
    dropLand(r);
    r.edited = true;
    seekTo(code.startsWith('end') ? ne : ns, false);
    persist();
  }
  function splitRally() {
    const r = current();
    if (!r) return;
    pauseAndStop();
    const t = round3(Number(refs.video.currentTime));
    if (!(t - r.start >= MIN_LEN - 1e-6 && r.end - t >= MIN_LEN - 1e-6))
      return notify(`请在回合内选择拆分位置（两侧至少 ${MIN_LEN} 秒）`);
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
    dropLand(r);
    dropLand(second);
    r.fallback = second.fallback = false;
    state.rallies.splice(idx + 1, 0, second);
    if (state.status === 'pending' || state.status === 'anomaly') state.status = 'all';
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
    dropLand(merged);
    if (state.status === 'pending' || state.status === 'anomaly') state.status = 'all';
    if (!matchesFilter(merged)) state.filter = 'all';
    editSeq++;
    ensureCurrentVisible();
    render();
    scheduleSave();
  }
  function addRally() {
    pauseAndStop();
    const t = refs && refs.video && Number.isFinite(refs.video.currentTime)
      ? refs.video.currentTime
      : 0;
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
    const start = clamp(round3(t), gapStart, Math.max(gapStart, gapEnd - MIN_LEN));
    const end = Math.min(gapEnd, round3(start + 5));
    if (!(end - start >= MIN_LEN - 1e-6)) {
      if (gapEnd - gapStart >= MIN_LEN) {
        // Playhead is too close to the gap edge; use the gap start.
        const s2 = round3(gapStart);
        const e2 = Math.min(gapEnd, round3(s2 + 5));
        if (e2 - s2 >= MIN_LEN - 1e-6) return insertNew(s2, e2, insertAt);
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
    if (state.status !== 'all' && state.status !== 'selected')
      state.status = 'all';
    state.currentUid = r.uid;
    editSeq++;
    render();
    scheduleSave();
    notify('已手动新增回合');
  }
  function matchesFilter(r) {
    const f = DUR_FILTERS.find((x) => x[0] === state.filter) || DUR_FILTERS[2];
    return f[2](rallyLen(r));
  }
  function undo() {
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
  function batchSelect(kind) {
    if (!refs) return;
    if (kind === 'clear') {
      if (!state.rallies.some((r) => r.selected)) return notify('当前没有已选回合');
      pushHistory();
      for (const r of state.rallies) r.selected = false;
    } else if (kind === 'restore') {
      const next = new Map(
        state.rallies.map((r) => [
          r.uid,
          state.initialSelected.has(r.uid) ? !!state.initialSelected.get(r.uid) : false,
        ]),
      );
      let changed = false;
      for (const r of state.rallies)
        if (!!r.selected !== next.get(r.uid)) {
          changed = true;
          break;
        }
      if (!changed) return notify('当前已是初始勾选状态');
      pushHistory();
      for (const r of state.rallies) r.selected = next.get(r.uid);
    } else {
      const vis = visibleList();
      if (!vis.length) return notify('当前列表没有回合');
      if (kind === 'all') {
        if (vis.every((x) => x.r.selected)) return notify('当前列表已全部勾选');
        pushHistory();
        for (const { r } of vis) r.selected = true;
      } else {
        pushHistory();
        for (const { r } of vis) r.selected = !r.selected;
      }
    }
    ensureCurrentVisible();
    persist();
  }
  function setDurationFilter(key) {
    if (!DUR_FILTERS.some((f) => f[0] === key) || state.filter === key) return;
    state.filter = key;
    pauseAndStop();
    ensureCurrentVisible();
    if (current()) seekTo(clipRange(current())[0], false);
    if (refs) refs.cards.scrollTop = 0;
    render();
  }
  function setStatusFilter(key) {
    if (!STATUS_FILTERS.some((f) => f[0] === key) || state.status === key) return;
    state.status = key;
    pauseAndStop();
    ensureCurrentVisible();
    if (current()) seekTo(clipRange(current())[0], false);
    if (refs) refs.cards.scrollTop = 0;
    render();
  }

  // ---------- pointer editing on timeline ----------
  function timeFromClientX(clientX) {
    const rect = refs.track.getBoundingClientRect();
    const dur = totalDuration();
    const ratio = rect.width > 0 ? (clientX - rect.left) / rect.width : 0;
    return clamp(windowStart + ratio * windowLength, 0, dur);
  }
  function attachDrag() {
    window.addEventListener('pointermove', onWinPointerMove, { passive: false });
    window.addEventListener('pointerup', onWinPointerUp);
    window.addEventListener('pointercancel', onWinPointerCancel);
  }
  function detachDrag() {
    window.removeEventListener('pointermove', onWinPointerMove);
    window.removeEventListener('pointerup', onWinPointerUp);
    window.removeEventListener('pointercancel', onWinPointerCancel);
  }
  function onTrackPointerDown(e) {
    if (!refs || (e.button !== undefined && e.button !== 0)) return;
    if (state.drag) finishDrag(true);
    const r = current();
    const el = e.target.closest ? e.target.closest('[data-drag]') : null;
    let mode = el ? el.dataset.drag : 'seek';
    if (mode !== 'seek' && !r) mode = 'seek';
    const t0 = timeFromClientX(e.clientX);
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
      origStart: r.start,
      origEnd: r.end,
      origLand: r.land ? clone(r.land) : r.land,
      origVerified: r.verified,
      origEdited: r.edited,
      historyPushed: false,
      moved: false,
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
    applyDragTime(t);
  }
  function onWinPointerUp(e) {
    const d = state.drag;
    if (!d) return;
    if (d.pointerId !== undefined && e.pointerId !== undefined && d.pointerId !== e.pointerId)
      return;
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
    const d = state.drag;
    if (!d) return;
    const r = findRally(d.uid);
    if (!r) return finishDrag(true);
    const dur = totalDuration();
    const idx = state.rallies.indexOf(r);
    const { minStart, maxEnd } = boundsFor(idx, r);
    let ns = d.origStart;
    let ne = d.origEnd;
    if (d.mode === 'start') {
      ns = clamp(t, minStart, d.origEnd - MIN_LEN);
    } else if (d.mode === 'end') {
      ne = clamp(t, d.origStart + MIN_LEN, maxEnd);
    } else {
      const len = d.origEnd - d.origStart;
      const hi = Math.max(minStart, maxEnd - len);
      ns = clamp(d.origStart + (t - d.startT), minStart, hi);
      ne = ns + len;
    }
    ns = d.mode === 'end' ? d.origStart : Math.max(minStart, round3(ns));
    ne = d.mode === 'start' ? d.origEnd : Math.min(maxEnd, round3(ne));
    if (!(ne - ns >= 0.1 - 1e-6)) return;
    if (ns < -1e-6 || ne > dur + 1e-6) return;
    if (ns < minStart - 1e-6 || ne > maxEnd + 1e-6) return;
    if (ns === r.start && ne === r.end) return;
    if (!d.historyPushed) {
      pushHistory();
      d.historyPushed = true;
    }
    r.start = ns;
    r.end = ne;
    r.land = d.origLand;
    r.verified = d.origVerified;
    dropLand(r);
    d.moved = true;
    updateRangeDom();
    const seekT = d.mode === 'end' ? ne : ns;
    try {
      refs.video.currentTime = clamp(seekT, 0, dur);
    } catch (err) {}
    updatePlayheadUi(seekT);
    renderHead();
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
    if (d.mode === 'seek') {
      render();
      return;
    }
    const r = findRally(d.uid);
    if (r && cancel) {
      if (d.historyPushed) state.undo.pop();
      r.start = d.origStart;
      r.end = d.origEnd;
      r.land = d.origLand;
      r.verified = d.origVerified;
      r.edited = d.origEdited;
      render();
      return;
    }
    if (!cancel && !d.moved && d.mode === 'move') seekTo(d.startT, false);
    if (!d.moved || !r) {
      if (d.historyPushed) state.undo.pop();
      if (r) {
        r.start = d.origStart;
        r.end = d.origEnd;
        r.land = d.origLand;
        r.verified = d.origVerified;
        r.edited = d.origEdited;
      }
      render();
      return;
    }
    if (r.start === d.origStart && r.end === d.origEnd) {
      if (d.historyPushed) state.undo.pop();
      r.land = d.origLand;
      r.verified = d.origVerified;
      r.edited = d.origEdited;
      render();
      return;
    }
    r.edited = true;
    dropLand(r);
    persist();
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
    state.initialSelected = new Map(state.rallies.map((r) => [r.uid, !!r.selected]));
    state.undo = [];
    state.currentUid = null;
    state.filter = 'ge10';
    refs.overview.checked = false;
    state.sort = 'orig';
    state.status = 'all';
    state.loop = false;
    state.previewing = false;
    state.exportOpen = false;
    state.pendingSeek = null;
    state.mediaSrc = '';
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
    for (const r of incoming)
      if (!state.initialSelected.has(r.uid)) state.initialSelected.set(r.uid, !!r.selected);
    ensureCurrentVisible();
  }
  function syncVideoSource() {
    const main = video;
    let src = '';
    if (main) src = main.src || main.currentSrc || '';
    if (!src && state.id) src = '/' + encodeURIComponent(state.id) + '/video.mp4';
    if (!src || !refs) return;
    const v = refs.video;
    if (state.mediaSrc === src) return;
    state.mediaSrc = src;
    try {
      v.src = src;
      v.load();
    } catch (e) {}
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
    syncVideoSource();
    if (state.pendingSeek != null && refs.video.readyState >= 1) {
      const t = state.pendingSeek;
      state.pendingSeek = null;
      try {
        refs.video.currentTime = clamp(t, 0, totalDuration());
      } catch (e) {}
    }
    try {
      refs.video.playbackRate = Number(refs.speed.value) || state.speed || 1;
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
      await fn();
      state.exportOpen = false;
    });
  }

  // ---------- keyboard ----------
  function key(e) {
    if (!state.visible || !refs || section.hidden) return false;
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
    const ctrl = e.ctrlKey || e.metaKey;
    if (ctrl) {
      if (k === 'z' && !e.shiftKey && !e.altKey) {
        if (!e.repeat) undo();
        e.preventDefault();
        return true;
      }
      return false;
    }
    if (e.altKey) return false;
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
