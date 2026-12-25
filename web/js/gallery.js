'use strict';
// Video gallery: folder scanning, date grouping, preview dialog and import-to-project flow.
(() => {
  const galleryView = document.getElementById('galleryView');
  if (!galleryView) return;

  const PAGE = 60;
  const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  const STEP_NAMES = ['', '回合识别', '回合筛选', '球路分析', '运动员分析', '综合复盘'];
  const VIEW_LABELS = { all: '全部', unanalyzed: '未分析', analyzing: '分析中', analyzed: '已分析' };

  const state = {
    snap: null,
    filter: 'all',
    query: '',
    groupMode: 'date',
    limits: Object.create(null),
    visible: false,
    visibleItems: [],
    signature: '',
    refreshing: false,
    refreshQueued: false,
    pollTimer: 0,
    lastStatus: new Map(),
    view: 'gallery',
    importing: new Set(),
    preview: null,
  };

  // ---------- Helpers ----------
  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    })[ch]);
  }
  function formatSize(n) {
    if (!Number.isFinite(n)) return '—';
    if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(1) + ' GB';
    if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + ' MB';
    if (n >= 1024) return Math.round(n / 1024) + ' KB';
    return Math.max(0, Math.round(n)) + ' B';
  }
  function formatClock(t) {
    if (!Number.isFinite(t) || t <= 0) return '--:--';
    const s = Math.round(t);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = s % 60;
    const mm = String(m).padStart(2, '0');
    const ss = String(sec).padStart(2, '0');
    return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
  }
  function formatDateTime(ts) {
    const d = new Date(ts);
    if (Number.isNaN(d.getTime())) return '—';
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  }
  function dateLabel(iso) {
    const [y, m, d] = String(iso || '').split('-').map(Number);
    if (!y || !m || !d) return iso || '未知日期';
    const dt = new Date(y, m - 1, d);
    return `${y}年${m}月${d}日 · ${WEEKDAYS[dt.getDay()]}`;
  }
  function baseName(path) {
    return String(path || '').split(/[\\/]/).filter(Boolean).pop() || String(path || '');
  }
  function dirLabel(it) {
    const parts = String(it.rel || '').split('/');
    parts.pop();
    if (parts.length) return parts.join('/');
    return baseName(it.folder);
  }
  function resolutionText(it) {
    if (it.width && it.height) return `${it.width}×${it.height}`;
    return '—';
  }
  function fpsText(it) {
    return Number.isFinite(it.fps) ? `${+it.fps.toFixed(3)} fps` : '—';
  }
  function isQueued(it) {
    return it.status === 'analyzing' && it.progress && it.progress.percent === 0;
  }
  function statusBadge(it) {
    if (it.status === 'analyzed') return '<span class="gCardBadge is-analyzed">已分析</span>';
    if (it.status === 'analyzing') {
      if (isQueued(it)) return `<span class="gCardBadge is-analyzing" data-live-badge="${it.id}">排队中</span>`;
      const pct = Math.round(it.progress?.percent ?? 0);
      return `<span class="gCardBadge is-analyzing" data-live-badge="${it.id}">分析中 ${pct}%</span>`;
    }
    return '<span class="gCardBadge">未分析</span>';
  }
  function canImport(it) {
    return it.status === 'unanalyzed' && !it.tooLarge && !it.probeError;
  }
  function thumbSrc(it) {
    if (it.unlinked) return `/${encodeURIComponent(it.project.id)}/thumb?frame=60`;
    if (it.thumb) return `/gallery/thumb/${it.id}?v=${encodeURIComponent(it.stamp || '1')}`;
    if (it.status === 'analyzed' && it.project) return `/${encodeURIComponent(it.project.id)}/thumb?frame=60`;
    return '';
  }
  function previewSrc(it) {
    if (it.status === 'analyzed' && it.project) return `/${encodeURIComponent(it.project.id)}/video.mp4`;
    if (it.unlinked) return '';
    return `/gallery/media/${it.id}`;
  }
  function noteFor(it) {
    if (it.status === 'analyzed' && it.project) {
      const p = it.project;
      return { cls: '', text: `${p.rallies} 个回合 · 已选 ${p.selected} · ${STEP_NAMES[p.step] || '综合复盘'}` };
    }
    if (it.status === 'analyzing') {
      return { cls: 'is-progress', text: it.progress?.text || '等待分析', live: true };
    }
    if (it.error) return { cls: 'is-error', text: it.error };
    if (it.tooLarge) return { cls: 'is-error', text: '超过 50 GB，无法导入分析' };
    if (it.probeError) return { cls: 'is-error', text: it.probeError };
    if (Number.isFinite(it.duration)) return { cls: '', text: `${it.width || '?'}×${it.height || '?'} · ${fpsText(it)}` };
    return { cls: '', text: '正在读取视频信息…' };
  }

  function normalizeUnlinked(p) {
    return {
      id: `p:${p.id}`,
      unlinked: true,
      name: p.name,
      path: p.sourcePath || '',
      folder: '',
      rel: '',
      date: '',
      size: null,
      mtime: (p.updated || 0) * 1000,
      duration: p.duration,
      width: null,
      height: null,
      fps: null,
      thumb: true,
      status: 'analyzed',
      project: p,
      progress: null,
      error: null,
      probeError: null,
      tooLarge: false,
      stamp: p.updated,
    };
  }

  // ---------- Snapshot & rendering ----------
  function matches(it) {
    if (state.filter !== 'all' && it.status !== state.filter) return false;
    const q = state.query;
    if (!q) return true;
    return it.name.toLowerCase().includes(q) || it.rel.toLowerCase().includes(q) ||
      it.path.toLowerCase().includes(q);
  }

  function buildGroups(snap) {
    const items = snap.items.filter(matches);
    if (state.groupMode === 'date') {
      const map = new Map();
      for (const it of items) {
        if (!map.has(it.date)) map.set(it.date, []);
        map.get(it.date).push(it);
      }
      return [...map.entries()]
        .sort((a, b) => (a[0] < b[0] ? 1 : a[0] > b[0] ? -1 : 0))
        .map(([date, rows]) => ({
          key: 'd:' + date,
          title: dateLabel(date),
          sub: '',
          items: rows,
        }));
    }
    const map = new Map();
    for (const it of items) {
      const parts = String(it.rel || '').split('/');
      const first = parts.length > 1 ? parts[0] : '';
      const key = `f:${it.folder}::${first}`;
      if (!map.has(key)) {
        map.set(key, {
          key,
          title: first ? `${baseName(it.folder)} / ${first}` : `${baseName(it.folder)} / 根目录`,
          sub: it.folder,
          items: [],
        });
      }
      map.get(key).items.push(it);
    }
    return [...map.values()].sort((a, b) => a.title.localeCompare(b.title, 'zh-Hans-CN'));
  }

  function groupStats(rows) {
    const analyzed = rows.filter((r) => r.status === 'analyzed').length;
    const analyzing = rows.filter((r) => r.status === 'analyzing').length;
    return [analyzed ? `<b>${analyzed}</b> 已分析` : '', analyzing ? `${analyzing} 分析中` : '']
      .filter(Boolean).join(' · ');
  }

  function cardHtml(it) {
    const note = noteFor(it);
    const duration = it.duration ?? it.project?.duration ?? null;
    const src = thumbSrc(it);
    const initial = esc((it.name || '?').slice(0, 1).toUpperCase());
    const classes = ['gCard'];
    if (it.status === 'analyzed') classes.push('is-analyzed');
    if (it.status === 'analyzing') classes.push('is-analyzing');
    const progress = it.status === 'analyzing'
      ? `<div class="gCardProgress"><i data-live-bar="${it.id}" style="width:${isQueued(it) ? 0 : Math.max(0, Math.min(100, it.progress?.percent ?? 0))}%"></i></div>`
      : '';
    const thumbInner = src
      ? `<span class="gThumbFallback">${initial}</span><img loading="lazy" alt="" src="${esc(src)}" />`
      : `<span class="gThumbFallback">${initial}</span>${it.probeError || it.unlinked ? '' : '<span class="gThumbSkeleton"></span>'}`;
    let actions = '';
    if (it.unlinked) {
      actions = `<button type="button" class="gBtnGhost" data-act="preview">预览</button>
        <button type="button" class="gBtnLime" data-act="open">打开复盘</button>`;
    } else if (it.status === 'analyzed') {
      actions = `<button type="button" class="gBtnGhost" data-act="preview">预览</button>
        <button type="button" class="gBtnLime" data-act="open">打开复盘</button>`;
    } else if (it.status === 'analyzing') {
      actions = `<button type="button" class="gBtnGhost" data-act="preview">预览</button>
        <span class="gBtnRunning">${isQueued(it) ? '等待导入队列' : '后台分析中'}</span>`;
    } else {
      const disabled = canImport(it) ? '' : 'disabled';
      const title = it.tooLarge ? '超过 50 GB，无法导入' : it.probeError ? it.probeError : '';
      actions = `<button type="button" class="gBtnGhost" data-act="preview">预览</button>
        <button type="button" class="gBtnLime" data-act="import" ${disabled} title="${esc(title)}">导入分析</button>`;
    }
    const meta = it.unlinked
      ? (it.path ? String(it.path).replace(/[\\/][^\\/]+$/, '') || '原片目录' : '项目数据目录 · 无原片路径')
      : `${dirLabel(it)} · ${formatSize(it.size)}`;
    return `<article class="${classes.join(' ')}" data-id="${esc(it.id)}">
      <button type="button" class="gCardThumb" data-act="preview" aria-label="预览 ${esc(it.name)}">
        ${thumbInner}
        ${statusBadge(it)}
        <span class="gCardDuration">${formatClock(duration)}</span>
        <span class="gPlayHint" aria-hidden="true">▶</span>
        ${progress}
      </button>
      <div class="gCardBody">
        <h3 class="gCardName" title="${esc(it.rel || it.name)}">${esc(it.name)}</h3>
        <span class="gCardMeta" title="${esc(it.folder || it.path)}">${esc(meta)}</span>
        <span class="gCardNote ${note.cls}" data-live-note="${it.id}" title="${esc(note.text)}">${esc(note.text)}</span>
      </div>
      <div class="gCardActions">${actions}</div>
    </article>`;
  }

  function renderFolders(snap) {
    const list = document.getElementById('gFolderList');
    list.innerHTML = snap.folders.map((f) => `
      <div class="gFolderRow ${f.exists ? '' : 'is-missing'}" data-folder="${esc(f.path)}">
        <span class="gFolderIcon" aria-hidden="true">▤</span>
        <div class="gFolderMeta">
          <b title="${esc(f.path)}">${esc(f.path)}</b>
          <small>${f.exists ? '只读扫描 · 不修改原文件' : '文件夹不存在或无法访问，重新连接后可点击重扫'}</small>
        </div>
        <span class="gFolderCount">${f.count} 个视频</span>
        <div class="gFolderActions">
          <button type="button" data-fact="rescan" ${f.exists ? '' : 'disabled'} title="重新扫描此文件夹">↻ 重扫</button>
          <button type="button" data-fact="remove" class="gFolderRemove" title="仅从画廊移除，不会删除任何文件">移除</button>
        </div>
      </div>`).join('');
  }

  function renderFilters(snap) {
    const s = snap.stats;
    const counts = { all: s.total, unanalyzed: 0, analyzing: s.analyzing, analyzed: s.analyzed };
    counts.unanalyzed = Math.max(0, s.total - s.analyzed - s.analyzing);
    const el = document.getElementById('gFilters');
    el.innerHTML = ['all', 'unanalyzed', 'analyzing', 'analyzed']
      .map((key) => `<button type="button" role="tab" data-filter="${key}" aria-pressed="${state.filter === key}">${VIEW_LABELS[key]}<span class="gCount">${counts[key]}</span></button>`)
      .join('');
  }

  function renderStats(snap) {
    const s = snap.stats;
    const parts = [`<b>${s.total}</b> 个视频`];
    if (snap.folders.length) parts.push(`${snap.folders.length} 个文件夹`);
    parts.push(`已分析 <b class="gStatDone">${s.analyzed}</b>`);
    if (s.analyzing) parts.push(`<span class="gStatRunning">分析中 ${s.analyzing}</span>`);
    if (s.pending) parts.push(`正在读取 ${s.pending} 个视频信息`);
    parts.push(`<b>${formatSize(s.bytes)}</b>`);
    if (s.unlinked) parts.push(`其他已分析项目 <b>${s.unlinked}</b>`);
    document.getElementById('gStats').innerHTML = parts.join(' · ');
  }

  function renderGroups(snap) {
    const groups = buildGroups(snap);
    const container = document.getElementById('gGroups');
    const empty = document.getElementById('gEmpty');
    const noMatch = document.getElementById('gNoMatch');
    const hasFolders = snap.folders.length > 0;
    empty.hidden = hasFolders;
    state.visibleItems = [];
    if (!groups.length) {
      container.innerHTML = '';
      if (hasFolders) {
        noMatch.hidden = false;
        noMatch.textContent = snap.items.length
          ? '没有符合当前筛选或搜索条件的视频。'
          : '已添加的文件夹中没有找到视频文件（支持 MP4 / MOV / M4V，忽略隐藏目录与空文件）。';
      } else {
        noMatch.hidden = true;
      }
      return;
    }
    noMatch.hidden = true;
    const html = groups.map((group) => {
      const limit = state.limits[group.key] || PAGE;
      const shown = group.items.slice(0, limit);
      for (const it of shown) state.visibleItems.push(it);
      const more = group.items.length > shown.length
        ? `<div class="gMoreRow"><button type="button" data-more="${esc(group.key)}">显示更多（还有 ${group.items.length - shown.length} 个）</button></div>`
        : '';
      const sub = group.sub ? `<small>${esc(group.sub)}</small>` : '';
      return `<section class="gGroup" data-group="${esc(group.key)}">
        <div class="gGroupHead">
          <div><h2>${esc(group.title)}</h2>${sub}</div>
          <span class="gGroupStats">${group.items.length} 个${groupStats(group.items) ? ' · ' + groupStats(group.items) : ''}</span>
        </div>
        <div class="gGrid">${shown.map(cardHtml).join('')}</div>
        ${more}
      </section>`;
    }).join('');
    container.innerHTML = html;
  }

  function renderUnlinked(snap) {
    const section = document.getElementById('gUnlinked');
    const grid = document.getElementById('gUnlinkedGrid');
    if (!snap.unlinked.length) {
      section.hidden = true;
      grid.innerHTML = '';
      return;
    }
    section.hidden = false;
    grid.innerHTML = snap.unlinked.map((p) => cardHtml(normalizeUnlinked(p))).join('');
  }

  function sigOf(snap) {
    const items = snap.items.map((i) => [
      i.id, i.status, i.thumb ? 1 : 0, i.duration, i.width, i.height, i.fps, i.stamp,
      i.project?.id, i.project?.rallies, i.project?.selected, i.project?.step,
      i.probeError, i.tooLarge, i.error, i.folder, i.rel, i.date,
    ].join('|')).join(';');
    const unlinked = snap.unlinked.map((p) => [p.id, p.name, p.step, p.rallies, p.selected, p.updated].join('|')).join(';');
    const folders = snap.folders.map((f) => [f.path, f.count, f.exists ? 1 : 0].join('|')).join(';');
    const limits = Object.entries(state.limits).map(([k, v]) => `${k}=${v}`).join(',');
    return `${items}::${unlinked}::${folders}::${state.groupMode}::${state.filter}::${state.query}::${limits}`;
  }

  function hydrateImages(root) {
    for (const img of root.querySelectorAll('.gCardThumb img')) {
      const done = () => img.classList.add('is-loaded');
      if (img.complete && img.naturalWidth > 0) done();
      else {
        img.addEventListener('load', done, { once: true });
        img.addEventListener('error', () => {
          img.remove();
          const sk = img.parentElement?.querySelector('.gThumbSkeleton');
          if (sk) sk.remove();
        }, { once: true });
      }
    }
  }

  function updateLive(snap) {
    const byId = new Map(snap.items.map((i) => [i.id, i]));
    for (const el of galleryView.querySelectorAll('[data-live-badge]')) {
      const id = el.getAttribute('data-live-badge');
      const it = byId.get(id);
      if (!it || it.status !== 'analyzing') continue;
      const pct = isQueued(it) ? 0 : Math.round(it.progress?.percent ?? 0);
      el.textContent = isQueued(it) ? '排队中' : `分析中 ${pct}%`;
      const bar = galleryView.querySelector(`[data-live-bar="${CSS.escape(id)}"]`);
      if (bar) bar.style.width = `${Math.max(0, Math.min(100, pct))}%`;
      const note = galleryView.querySelector(`[data-live-note="${CSS.escape(id)}"]`);
      if (note && it.progress?.text) {
        note.textContent = it.progress.text;
        note.title = it.progress.text;
      }
    }
  }

  function renderAll() {
    const snap = state.snap;
    if (!snap) return;
    renderStats(snap);
    renderFolders(snap);
    renderFilters(snap);
    const sig = sigOf(snap);
    if (sig !== state.signature) {
      state.signature = sig;
      renderGroups(snap);
      renderUnlinked(snap);
      hydrateImages(galleryView);
    } else {
      updateLive(snap);
    }
    const footer = document.getElementById('gFooter');
    footer.textContent = snap.folders.length
      ? '画廊只读取原视频位置，不会修改或移动原文件；缩略图与视频信息缓存在本机 data/ 目录。'
      : '';
  }

  // ---------- Snapshot loading & polling ----------
  function applySnapshot(snap) {
    const previous = state.snap;
    const prevStatus = new Map();
    if (previous) for (const it of previous.items) prevStatus.set(it.id, it);
    state.snap = snap;
    // Notify when background analyses finish or fail while the user stays in the gallery.
    for (const it of snap.items) {
      const old = prevStatus.get(it.id);
      if (!old || old.status === it.status) continue;
      if (old.status === 'analyzing' && it.status === 'analyzed') {
        notify(`分析完成：${it.name}`);
      } else if (old.status === 'analyzing' && it.status === 'unanalyzed' && it.error) {
        notify(`分析失败：${it.error}`);
      }
    }
    renderAll();
    syncPreview();
    schedulePoll(snap);
  }

  function schedulePoll(snap) {
    clearTimeout(state.pollTimer);
    if (snap && snap.active) {
      state.pollTimer = setTimeout(() => refresh(), 1500);
    }
  }

  async function refresh() {
    if (state.refreshing) {
      state.refreshQueued = true;
      return;
    }
    state.refreshing = true;
    try {
      applySnapshot(await api('api/gallery'));
    } catch (e) {
      if (state.visible) notify(e.message || '无法加载视频画廊');
    } finally {
      state.refreshing = false;
      if (state.refreshQueued) {
        state.refreshQueued = false;
        refresh();
      }
    }
  }

  // ---------- Folder actions ----------
  async function addFolder(rawPath) {
    const path = String(rawPath || '').trim();
    if (!path) return notify('请输入文件夹的完整路径');
    const button = document.getElementById('gFolderAdd');
    button.disabled = true;
    try {
      applySnapshot(await api('api/gallery/folders', JSON.stringify({ path }), { 'Content-Type': 'application/json' }));
      document.getElementById('gFolderPath').value = '';
      notify('已添加文件夹，正在扫描视频…');
    } catch (e) {
      notify(e.message || '无法添加文件夹');
    } finally {
      button.disabled = false;
    }
  }

  async function removeFolder(path) {
    try {
      applySnapshot(await api('api/gallery/folders/remove', JSON.stringify({ path }), { 'Content-Type': 'application/json' }));
      notify('已从画廊移除文件夹，原文件与已分析项目不受影响');
    } catch (e) {
      notify(e.message || '无法移除文件夹');
    }
  }

  async function rescanFolder(path) {
    try {
      applySnapshot(await api('api/gallery/scan', JSON.stringify(path ? { path } : {}), { 'Content-Type': 'application/json' }));
      notify(path ? '已重新扫描文件夹' : '已重新扫描全部文件夹');
    } catch (e) {
      notify(e.message || '扫描失败');
    }
  }

  // ---------- Actions ----------
  async function openProject(projectId) {
    if (!projectId) return;
    closePreview();
    if (!window.app?.openProject) return notify('工作台尚未就绪');
    await window.app.openProject(projectId);
  }

  async function importItem(it) {
    if (!it || state.importing.has(it.path)) return;
    if (!canImport(it)) {
      return notify(it.tooLarge ? '超过 50 GB，无法导入分析' : it.probeError || '该视频暂不支持导入');
    }
    state.importing.add(it.path);
    try {
      const res = await api('api/gallery/import', JSON.stringify({ path: it.path }), { 'Content-Type': 'application/json' });
      if (res.existing && !res.analyzing) {
        notify('该视频已分析过，正在打开已有项目');
        await openProject(res.id);
        return;
      }
      notify(res.existing ? '该视频正在分析中' : '已开始导入并分析，进度会显示在卡片上');
      await refresh();
    } catch (e) {
      notify(e.message || '导入失败');
    } finally {
      state.importing.delete(it.path);
    }
  }

  function handleCardAction(e) {
    const trigger = e.target.closest('[data-act]');
    if (!trigger) return;
    const card = trigger.closest('[data-id]');
    if (!card) return;
    const id = card.getAttribute('data-id');
    const snap = state.snap;
    if (!snap) return;
    let it = null;
    let list = null;
    if (id.startsWith('p:')) {
      const p = snap.unlinked.find((row) => `p:${row.id}` === id);
      if (!p) return;
      it = normalizeUnlinked(p);
      list = snap.unlinked.map(normalizeUnlinked);
    } else {
      it = snap.items.find((row) => row.id === id);
      if (!it) return;
      list = state.visibleItems.length ? state.visibleItems : snap.items;
    }
    const act = trigger.getAttribute('data-act');
    if (act === 'preview') openPreview(it, list);
    else if (act === 'open') openProject(it.project?.id);
    else if (act === 'import') importItem(it);
  }

  // ---------- Preview dialog ----------
  function currentPreviewItem() {
    const preview = state.preview;
    if (!preview) return null;
    const snap = state.snap;
    if (!snap) return null;
    const base = preview.item;
    if (base.unlinked) {
      const p = snap.unlinked.find((row) => row.id === base.project?.id);
      return p ? normalizeUnlinked(p) : null;
    }
    return snap.items.find((row) => row.id === base.id) || null;
  }

  function previewMetaCells(it) {
    const cells = [
      ['时长', it.unlinked ? '—' : formatClock(it.duration ?? it.project?.duration)],
      ['分辨率', it.unlinked ? '查看项目' : resolutionText(it)],
      ['帧率', it.unlinked ? '查看项目' : fpsText(it)],
      ['大小', it.unlinked ? '—' : formatSize(it.size)],
      ['修改时间', it.unlinked ? formatDateTime(it.mtime) : formatDateTime(it.mtime * 1000)],
    ];
    return cells.map(([label, value]) => `<div class="gMetaCell"><small>${label}</small><b title="${esc(value)}">${esc(value)}</b></div>`).join('');
  }

  function syncPreview() {
    const preview = state.preview;
    const dialog = document.getElementById('previewDialog');
    if (!preview || !dialog.open) return;
    const it = currentPreviewItem();
    if (!it) {
      closePreview();
      return;
    }
    preview.item = it;
    document.getElementById('gPreviewPos').textContent = `${preview.index + 1} / ${preview.items.length}`;
    document.getElementById('gPreviewName').textContent = it.name;
    const badgeMap = {
      analyzed: ['is-analyzed', '已分析'],
      analyzing: ['is-analyzing', isQueued(it) ? '排队中' : `分析中 ${Math.round(it.progress?.percent ?? 0)}%`],
      unanalyzed: ['', '未分析'],
    };
    const [badgeCls, badgeText] = badgeMap[it.status] || ['', ''];
    const badge = document.getElementById('gPreviewBadge');
    badge.className = 'gPreviewBadge ' + badgeCls;
    badge.textContent = badgeText;
    document.getElementById('gPreviewPath').textContent = it.path || '项目数据目录（未引用原片）';
    const meta = it.unlinked
      ? `<div class="gMetaCell"><small>回合数</small><b>${it.project.rallies} 个</b></div>
         <div class="gMetaCell"><small>已选回合</small><b>${it.project.selected} 个</b></div>
         <div class="gMetaCell"><small>分析步骤</small><b>${esc(STEP_NAMES[it.project.step] || '综合复盘')}</b></div>
         <div class="gMetaCell"><small>时长</small><b>${esc(formatClock(it.project.duration))}</b></div>`
      : previewMetaCells(it);
    document.getElementById('gPreviewMeta').innerHTML = meta;
    const action = document.getElementById('gPreviewAction');
    const fallbackAction = document.getElementById('gPreviewFallbackAction');
    fallbackAction.hidden = it.status === 'analyzing';
    if (it.status === 'analyzed') {
      action.textContent = '打开复盘';
      action.disabled = false;
      action.dataset.act = 'open';
      fallbackAction.textContent = '打开复盘';
    } else if (it.status === 'analyzing') {
      action.textContent = isQueued(it) ? '排队中' : `分析中 ${Math.round(it.progress?.percent ?? 0)}%`;
      action.disabled = true;
      action.dataset.act = '';
      fallbackAction.textContent = isQueued(it) ? '排队中…' : '分析中…';
    } else {
      action.textContent = '导入并分析';
      action.disabled = !canImport(it);
      action.dataset.act = 'import';
      fallbackAction.textContent = '导入并分析';
      if (!canImport(it)) action.title = it.tooLarge ? '超过 50 GB，无法导入' : it.probeError || '';
    }
  }

  function loadPreviewVideo(it) {
    const video = document.getElementById('gPreviewVideo');
    const fallback = document.getElementById('gPreviewFallback');
    const preview = state.preview;
    video.pause();
    fallback.hidden = true;
    video.hidden = false;
    if (it.unlinked) {
      video.removeAttribute('src');
      video.load();
      video.hidden = true;
      fallback.hidden = false;
      document.getElementById('gPreviewFallbackText').textContent = '该项目没有引用原片路径，打开复盘即可播放代理预览。';
      preview.src = '';
      return;
    }
    const src = previewSrc(it);
    preview.src = src;
    video.onerror = () => {
      if (state.preview !== preview) return;
      video.hidden = true;
      fallback.hidden = false;
      document.getElementById('gPreviewFallbackText').textContent =
        it.status === 'analyzed'
          ? '代理视频加载失败，请尝试重新打开复盘，或检查项目文件是否完整。'
          : '视频可能使用浏览器不支持的编码（如 HEVC），导入分析后会生成兼容的代理预览。';
    };
    video.src = src;
    video.load();
    const played = video.play();
    if (played && typeof played.catch === 'function') played.catch(() => {});
  }

  function openPreview(it, list) {
    const dialog = document.getElementById('previewDialog');
    const items = (list && list.length ? list : [it]);
    let index = items.findIndex((row) => row.id === it.id);
    if (index < 0) {
      items.unshift(it);
      index = 0;
    }
    state.preview = { items: items.slice(), index, item: it, src: '' };
    if (!dialog.open) dialog.showModal();
    syncPreview();
    loadPreviewVideo(it);
  }

  function stepPreview(delta) {
    const preview = state.preview;
    if (!preview || preview.items.length < 2) return;
    preview.index = (preview.index + delta + preview.items.length) % preview.items.length;
    const next = preview.items[preview.index];
    const fresh = currentItemById(next.id) || next;
    preview.item = fresh;
    syncPreview();
    loadPreviewVideo(fresh);
  }

  function currentItemById(id) {
    const snap = state.snap;
    if (!snap) return null;
    if (id.startsWith('p:')) {
      const p = snap.unlinked.find((row) => `p:${row.id}` === id);
      return p ? normalizeUnlinked(p) : null;
    }
    return snap.items.find((row) => row.id === id) || null;
  }

  function closePreview() {
    const dialog = document.getElementById('previewDialog');
    const video = document.getElementById('gPreviewVideo');
    state.preview = null;
    try {
      video.pause();
    } catch (e) {}
    if (dialog.open) dialog.close();
    video.removeAttribute('src');
    video.load();
  }

  function fallbackAction() {
    const it = currentPreviewItem();
    if (!it) return;
    if (it.status === 'analyzed') openProject(it.project?.id);
    else importItem(it);
  }

  // ---------- View switching ----------
  function setNav(view) {
    for (const button of document.querySelectorAll('#viewSwitch button')) {
      if (button.dataset.view === view) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
    document.body.dataset.view = view;
  }

  function pauseWorkspaceVideo() {
    const v = document.getElementById('v');
    if (v) {
      try {
        v.pause();
      } catch (e) {}
    }
    document.querySelector('#selection video')?.pause();
  }

  async function showGallery() {
    if (state.view === 'workspace') {
      pauseWorkspaceVideo();
      try {
        if (typeof step === 'function' && step() === 2 && typeof flushSelection === 'function') {
          await flushSelection();
        }
      } catch (e) {
        notify(e.message || '修改尚未保存');
      }
    }
    state.view = 'gallery';
    state.visible = true;
    setNav('gallery');
    const main = document.querySelector('main');
    if (main) main.hidden = true;
    const empty = document.getElementById('empty');
    if (empty) empty.hidden = true;
    galleryView.hidden = false;
    window.scrollTo(0, 0);
    await refresh();
  }

  function showWorkspace() {
    state.view = 'workspace';
    state.visible = false;
    clearTimeout(state.pollTimer);
    closePreview();
    setNav('workspace');
    galleryView.hidden = true;
    const main = document.querySelector('main');
    const empty = document.getElementById('empty');
    const hasProject = Boolean(window.app?.hasProject?.());
    if (main) main.hidden = !hasProject;
    if (empty) empty.hidden = hasProject;
    if (window.app?.refreshLibrary) window.app.refreshLibrary().catch(() => {});
    if (window.app?.hasProject?.()) window.scrollTo(0, 0);
  }

  async function switchView(view) {
    if (view === state.view) return;
    if (view === 'gallery') {
      await showGallery();
      return;
    }
    if (state.view === 'workspace') return;
    pauseGalleryMedia();
    closePreview();
    await showWorkspace();
  }

  function pauseGalleryMedia() {
    const video = document.getElementById('gPreviewVideo');
    if (video) {
      try {
        video.pause();
      } catch (e) {}
    }
  }

  // ---------- Events ----------
  function bind() {
    for (const button of document.querySelectorAll('#viewSwitch button')) {
      button.addEventListener('click', () => {
        switchView(button.dataset.view).catch((e) => notify(e.message || String(e)));
      });
    }
    document.getElementById('gFolderForm').addEventListener('submit', (e) => {
      e.preventDefault();
      addFolder(document.getElementById('gFolderPath').value);
    });
    document.getElementById('gRefreshAll').addEventListener('click', async () => {
      if (!state.snap?.folders.length) return notify('请先添加录像文件夹');
      await rescanFolder(null);
    });
    document.getElementById('gFolderList').addEventListener('click', (e) => {
      const button = e.target.closest('[data-fact]');
      if (!button) return;
      const row = button.closest('[data-folder]');
      if (!row) return;
      const path = row.getAttribute('data-folder');
      if (button.dataset.fact === 'rescan') rescanFolder(path);
      else if (button.dataset.fact === 'remove') removeFolder(path);
    });
    document.getElementById('gFilters').addEventListener('click', (e) => {
      const button = e.target.closest('[data-filter]');
      if (!button) return;
      state.filter = button.dataset.filter;
      renderAll();
      syncPreviewQuiet();
      refresh();
    });
    const query = document.getElementById('gQuery');
    let queryTimer = 0;
    query.addEventListener('input', () => {
      clearTimeout(queryTimer);
      queryTimer = setTimeout(() => {
        state.query = query.value.trim().toLowerCase();
        if (state.snap) renderAll();
      }, 150);
    });
    document.getElementById('gGroupSwitch').addEventListener('click', (e) => {
      const button = e.target.closest('[data-group]');
      if (!button) return;
      state.groupMode = button.dataset.group;
      for (const b of document.querySelectorAll('#gGroupSwitch button')) {
        const on = b === button;
        b.classList.toggle('on', on);
        b.setAttribute('aria-pressed', String(on));
      }
      renderAll();
    });
    const groupClick = (e) => {
      const more = e.target.closest('[data-more]');
      if (more) {
        const key = more.getAttribute('data-more');
        state.limits[key] = (state.limits[key] || PAGE) + PAGE;
        renderAll();
        return;
      }
      handleCardAction(e);
    };
    document.getElementById('gGroups').addEventListener('click', groupClick);
    document.getElementById('gUnlinkedGrid').addEventListener('click', handleCardAction);

    // Preview dialog
    const dialog = document.getElementById('previewDialog');
    dialog.addEventListener('click', (e) => {
      if (e.target === dialog) closePreview();
    });
    dialog.addEventListener('cancel', () => {
      // Native dialog closes on Esc; pause media via the close event below.
    });
    dialog.addEventListener('close', () => {
      const video = document.getElementById('gPreviewVideo');
      state.preview = null;
      try {
        video.pause();
      } catch (e) {}
      video.removeAttribute('src');
      video.load();
    });
    dialog.addEventListener('keydown', (e) => {
      if (e.target && e.target.tagName === 'VIDEO') return;
      if (e.key === 'ArrowLeft') {
        e.preventDefault();
        stepPreview(-1);
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        stepPreview(1);
      }
    });
    document.getElementById('gPreviewClose').addEventListener('click', closePreview);
    document.getElementById('gPrevItem').addEventListener('click', () => stepPreview(-1));
    document.getElementById('gNextItem').addEventListener('click', () => stepPreview(1));
    document.getElementById('gPreviewCopy').addEventListener('click', async () => {
      const it = currentPreviewItem();
      const text = it?.path || '';
      if (!text) return notify('该项目没有可复制的原片路径');
      try {
        await navigator.clipboard.writeText(text);
        notify('已复制视频路径');
      } catch (e) {
        notify('复制失败，请手动选择路径');
      }
    });
    const previewAction = () => {
      const it = currentPreviewItem();
      if (!it) return;
      if (it.status === 'analyzed') openProject(it.project?.id);
      else importItem(it);
    };
    document.getElementById('gPreviewAction').addEventListener('click', previewAction);
    document.getElementById('gPreviewFallbackAction').addEventListener('click', fallbackAction);
  }

  function syncPreviewQuiet() {
    // Re-open preview order is not needed when filters change; simply refresh info if open.
    syncPreview();
  }

  window.galleryUI = {
    start() {
      bind();
      showGallery();
    },
    show: showGallery,
    showWorkspace,
    refresh,
  };
})();
