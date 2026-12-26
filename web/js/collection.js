'use strict';
// Multi-source collections: ordered lists of rally references across projects.
(() => {
  const $c = (id) => document.getElementById(id);
  let list = [];
  let current = null;

  function apiBase() {
    return typeof api === 'function' ? api : null;
  }

  function notifyBase() {
    return typeof notify === 'function' ? notify : (text) => alert(text);
  }

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    })[ch]);
  }

  function clockText(t) {
    return Number.isFinite(t) ? `${Number(t).toFixed(1)}s` : '—';
  }

  async function fetchList() {
    const api = apiBase();
    if (!api) return [];
    list = await api('api/collections');
    return list;
  }

  async function fetchOne(id) {
    const api = apiBase();
    if (!api) return null;
    current = await api('api/collections/' + encodeURIComponent(id));
    const at = list.findIndex((item) => item.id === current.id);
    if (at >= 0) list[at] = current;
    else list.unshift(current);
    return current;
  }

  async function create(name = '新合集', items = []) {
    const api = apiBase();
    if (!api) return null;
    current = await api('api/collections', JSON.stringify({ name, items }), {
      'Content-Type': 'application/json',
    });
    list.unshift(current);
    return current;
  }

  async function save() {
    if (!current) return null;
    const api = apiBase();
    if (!api) return null;
    current = await api(
      'api/collections/' + encodeURIComponent(current.id),
      JSON.stringify({ name: $c('collectionName')?.value || current.name, items: current.items || [] }),
      { 'Content-Type': 'application/json' },
    );
    const at = list.findIndex((item) => item.id === current.id);
    if (at >= 0) list[at] = current;
    return current;
  }

  async function exportCurrent(denoise = false, avatar = null, cards = true) {
    if (!current) throw Error('请先选择合集');
    const api = apiBase();
    if (!api) throw Error('接口不可用');
    await save();
    const config = { overlay: true, denoise: Boolean(denoise), avatar: avatar || null };
    if (!cards) config.layers = ['ball', 'retain'];
    await api(
      'api/collections/' + encodeURIComponent(current.id) + '/export',
      JSON.stringify(config),
      { 'Content-Type': 'application/json' },
    );
    return '/' + current.id + '/highlight.mp4';
  }

  function setControls() {
    const select = $c('collectionSelect');
    const name = $c('collectionName');
    if (select) {
      select.replaceChildren(
        ...list.map((col) => new Option(`${col.name} · ${col.items.length} 段`, col.id)),
      );
      if (current) select.value = current.id;
      select.disabled = !list.length;
    }
    if (name) {
      name.value = current?.name || '';
      name.disabled = !current;
    }
    const exportBtn = $c('collectionExport');
    if (exportBtn) exportBtn.disabled = !current || !(current.items || []).length;
    const saveBtn = $c('collectionSave');
    if (saveBtn) saveBtn.disabled = !current;
    const denoise = $c('collectionDenoise');
    if (denoise) denoise.disabled = !current;
  }

  function render() {
    setControls();
    const summary = $c('collectionSummary');
    const items = $c('collectionItems');
    const empty = $c('collectionEmpty');
    if (!summary || !items || !empty) return;
    if (!current) {
      summary.textContent = '';
      items.replaceChildren();
      empty.hidden = false;
      return;
    }
    const valid = current.items.filter((item) => item.exists).length;
    const bad = current.items.length - valid;
    summary.innerHTML = `<span class="metaPill">${current.items.length} 段</span><span class="metaPill">${clockText(current.duration)}</span>${bad ? `<span class="statusPill todo">${bad} 段不可用</span>` : '<span class="statusPill done">全部可用</span>'}`;
    empty.hidden = current.items.length > 0;
    items.replaceChildren(
      ...current.items.map((item, index) => {
        const row = document.createElement('div');
        row.className = 'collectionItem' + (item.exists ? '' : ' is-invalid');
        row.innerHTML = `<span class="collectionOrder">${String(index + 1).padStart(2, '0')}</span>
          <div class="collectionMeta"><b>${escapeHtml(item.projectName)}</b><small>${escapeHtml(item.rally)} · ${item.exists ? clockText(item.duration) : escapeHtml(item.reason || '不可用')}</small></div>
          <div class="collectionItemActions">
            <button type="button" data-move="up" title="上移" ${index ? '' : 'disabled'}>↑</button>
            <button type="button" data-move="down" title="下移" ${index < current.items.length - 1 ? '' : 'disabled'}>↓</button>
            <button type="button" data-remove="1" title="移除">✕</button>
          </div>`;
        row.querySelector('[data-move="up"]')?.addEventListener('click', () => moveItem(index, -1));
        row.querySelector('[data-move="down"]')?.addEventListener('click', () => moveItem(index, 1));
        row.querySelector('[data-remove]')?.addEventListener('click', () => removeItem(index));
        return row;
      }),
    );
  }

  function moveItem(index, delta) {
    if (!current) return;
    const next = index + delta;
    if (next < 0 || next >= current.items.length) return;
    const items = current.items.slice();
    [items[index], items[next]] = [items[next], items[index]];
    current.items = items;
    render();
  }

  function removeItem(index) {
    if (!current) return;
    current.items.splice(index, 1);
    render();
  }

  async function openDialog(selectId = null) {
    if (!$c('collectionDialog')) return;
    try {
      await fetchList();
      if (selectId) {
        current = list.find((item) => item.id === selectId) || null;
        if (!current) await fetchOne(selectId);
      } else if (current && list.some((item) => item.id === current.id)) {
        await fetchOne(current.id);
      } else {
        current = list[0] || null;
        if (current) await fetchOne(current.id);
      }
      if (!current) await create('我的合集');
      render();
      $c('collectionDialog').showModal();
      $c('collectionName')?.focus();
    } catch (err) {
      notifyBase(err.message || String(err));
    }
  }

  function closeDialog() {
    $c('collectionDialog')?.close();
  }

  async function addRallies(projectId, projectName, railings) {
    if (!projectId || !Array.isArray(railings) || !railings.length) throw Error('没有可加入的回合');
    await fetchList();
    // Reuse the most recently updated collection so repeated additions build one list.
    const target = list[0];
    if (target) {
      current = await fetchOne(target.id);
    } else {
      current = await create(`${projectName || '项目'} 合集`);
    }
    current.items = current.items || [];
    for (const item of railings) {
      const exists = current.items.some(
        (row) => row.project === item.project && row.rally === item.rally,
      );
      if (!exists) current.items.push(item);
    }
    current = await save();
    render();
    return current;
  }

  function bind() {
    const dialog = $c('collectionDialog');
    if (!dialog) return;
    $c('collections')?.addEventListener('click', () => {
      openDialog().catch((err) => notifyBase(err.message || String(err)));
    });
    $c('collectionClose')?.addEventListener('click', closeDialog);
    dialog.addEventListener('click', (e) => {
      if (e.target === dialog) closeDialog();
    });
    $c('collectionSelect')?.addEventListener('change', async (e) => {
      try {
        await fetchOne(e.target.value);
        render();
      } catch (err) {
        notifyBase(err.message || String(err));
      }
    });
    $c('collectionNew')?.addEventListener('click', async () => {
      try {
        await create('新合集');
        render();
        $c('collectionName')?.focus();
      } catch (err) {
        notifyBase(err.message || String(err));
      }
    });
    $c('collectionSave')?.addEventListener('click', async () => {
      try {
        await save();
        render();
        notifyBase('已保存合集');
      } catch (err) {
        notifyBase(err.message || String(err));
      }
    });
    $c('collectionExport')?.addEventListener('click', async () => {
      const button = $c('collectionExport');
      const denoise = Boolean($c('collectionDenoise')?.checked);
      const avatar = $c('collectionAvatar')?.checked ? 'far' : null;
      const cards = $c('collectionCards') ? Boolean($c('collectionCards').checked) : true;
      try {
        if (button) button.disabled = true;
        if (typeof busy === 'function') busy(denoise ? '正在导出合集视频 · 音频降噪…' : '正在导出合集视频…');
        const href = await exportCurrent(denoise, avatar, cards);
        location.href = href;
      } catch (err) {
        notifyBase(err.message || String(err));
      } finally {
        if (button) button.disabled = false;
        if (typeof $ !== 'undefined') $('busy')?.close?.();
      }
    });
  }

  window.collectionUI = { addRallies, openDialog, fetchList, fetchOne, create, save, exportCurrent };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();
