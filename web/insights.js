/* Offline insights: all metrics come from the selected match and review scope. */
'use strict';
let reportData = null,
  requestId = 0;
const el = (id) => document.getElementById(id);
function table(head, lines) {
  return `<table><thead><tr>${head.map((h) => `<th>${h}</th>`).join('')}</tr></thead><tbody>${lines.map((line) => `<tr>${line.map((t) => `<td>${t}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}
function atButton(f, label) {
  return `<button data-frame="${f}">${label}</button>`;
}
function metricGrid(rows, key, title, unit) {
  const grid = Array.from({ length: 9 }, (_, i) => rows.flatMap((r) => r[key][i]));
  const max = Math.max(1, ...grid.map((b) => b.length));
  return `<div><h3>${title} · ${unit}</h3><small>网前 ↑　画面左 → 右</small><div class="matrix">${grid
    .map((b, i) => {
      const label = ['前', '中', '后'][Math.floor(i / 3)] + ['左', '中', '右'][i % 3],
        value = unit === '秒' ? (b.length / 30).toFixed(1) : b.length;
      return `<button ${b.length ? `data-frame="${b[0]}"` : 'disabled'} title="${label} · ${value}${unit}，跳到首次出现" style="background:rgba(21,126,155,${0.06 + (0.88 * b.length) / max})">${value}</button>`;
    })
    .join('')}</div></div>`;
}
function renderInsights() {
  if (!reportData) return;
  const group = reportData.rallies.filter(
      (r, i) => el('scope').value === 'all' || i === +el('scope').value,
    ),
    player = +el('athlete').value;
  const ms = group.map((r) => r.players[player]).filter(Boolean),
    shots = group.flatMap((r) => r.shots).filter((q) => q.player === player);
  const sum = (field) => ms.reduce((s, m) => s + m[field], 0);
  const back = ms.flatMap((m) => m.returns),
    ok = back.filter((t) => t !== null),
    seconds = sum('seconds'),
    coverage = (100 * seconds) / group.reduce((s, r) => s + r.duration, 0);
  const m = (title, value) => `<div><small>${title}</small><strong>${value}</strong></div>`;
  const longest = group.reduce((a, b) => (a.duration >= b.duration ? a : b));
  const confirmed = group.filter(
    (r) =>
      ['A', 'B'].includes(r.score.team) &&
      !r.score.finished &&
      rows()[reportData.rallies.indexOf(r)].winner,
  );
  const n = confirmed.length;
  const types = {};
  for (const q of shots) if (q.kind !== '待判') types[q.kind] = (types[q.kind] || 0) + 1;
  const dominant = Object.entries(types).sort((a, b) => b[1] - a[1])[0];
  let text = `<h3>本次复盘 · ${data.doubles ? '双打' : '单打'} / ${el('scope').selectedOptions[0].textContent}</h3><p>最长对抗 ${atButton(Math.ceil(longest.start * 30), clock(longest.start))}，持续 ${longest.duration} 秒。${group.length} 段中 ${n} 段已人工指定得分方。${n < group.length ? '未确认的回合不用于评价胜负。' : ''}</p>`;
  if (n) {
    const buckets = [
      [0, 5, '短回合'],
      [6, 14, '中回合'],
      [15, Infinity, '多拍回合'],
    ];
    const segments = buckets
      .map(([lo, hi, label]) => {
        const matches = confirmed.filter((r) => r.contacts > 0 && r.contacts >= lo && r.contacts <= hi);
        const won = matches.filter((r) => r.score.team === 'A').length;
        return matches.length ? `${label}：开局 A 队 ${won}/${matches.length} 分` : '';
      })
      .filter(Boolean);
    if (segments.length)
      text += `<p>${segments.join(' · ')}。以挥拍候选数分组（1–5、6–14、15+），只计已确认得分。</p>`;
  }
  if (ms.length) {
    text += `<h3>${playerLabel(player)} · ${player % 2 ? '远场' : '近场'}运动估算</h3><div class="numbers">${m('有效跑动', seconds ? sum('distance').toFixed(1) + ' m' : '—')}${m('平均速度', seconds ? (sum('distance') / seconds).toFixed(2) + ' m/s' : '—')}${m('峰值 · 0.2 秒窗口', seconds ? Math.max(...ms.map((m) => m.peak)).toFixed(1) + ' m/s' : '—')}${m('运动采样覆盖', Math.min(100, coverage).toFixed(0) + '%')}${m('挥拍候选', shots.length)}${m('回中次数 / 可评估', back.length ? `${ok.length} / ${back.length}` : '—')}</div>`;
    text += `<p>距离不跨越漏检和转场，含 ${sum('interpolated')} 帧短时插值。${coverage < 80 ? '覆盖偏低，距离可能明显低估。' : ''}${data.doubles ? '双打编号可能在遮挡后互换，不套用单打回中标准。' : '回中：离开中区击球后，在对方下一拍之前进入距网 3.1 米、半径 1.15 米的参考区。'}${ok.length ? '平均回中 ' + (ok.reduce((s, x) => s + x, 0) / ok.length).toFixed(2) + ' 秒。' : ''}</p>`;
    if (back.length >= 4 && ok.length * 2 < back.length)
      text += `<p>复盘建议：${back.length - ok.length} 次未在下一拍前进入参考区。建议先看落点与启动方向，判断是主动守边还是回位偏慢，再决定是否练习回中步法。</p>`;
    text += `<div class="maps">${metricGrid(ms, 'bins', '站位分布', '秒')}${metricGrid(ms, 'hits', '击球时站位', '次')}</div><p>按各图最大值着色。点击分区回放；仅计双打外线内的站位，不代表球的落点。</p>`;
    text += `<h3>逐拍球路 · ${playerLabel(player)}</h3><p>${dominant ? `可分类中最多的是${dominant[0]}（${dominant[1]} 次）。` : ''}仅分析相邻异方触球且球路覆盖充分的片段。初速由出拍后约 0.1–0.35 秒的球影反推，均速是整段飞行的平均；两者都是单目估算，不是测速仪读数。出拍后球影不足或拟合不稳时留空。类型来自轨迹规则，请结合原片判断。</p>`;
    if (shots.length)
      text += `<div class="scroll">${table(
        ['击球时间', '球路候选', '初速 km/h', '均速 km/h', '最高 m', '过网净空 m', '飞行 s', '观测占比'],
        shots.map((q) => [
          atButton(q.frame, clock(q.frame / 30)),
          q.kind,
          q.launch === null || q.launch === undefined ? '—' : '≈ ' + q.launch,
          q.speed ?? '—',
          q.height ?? '—',
          q.clearance ?? '—',
          q.seconds ?? '—',
          q.coverage === null ? '—' : Math.round(q.coverage * 100) + '%',
        ]),
      )}</div>`;
    else text += '<p>当前范围没有可靠的击球候选。</p>';
  } else text += '<p>完成球场标定和姿态分析后，可查看跑动、回中、站位及逐拍数据。</p>';
  const max = Math.max(1, ...group.map((r) => r.duration));
  text += `<h3>比分与节奏 · 按开局队伍</h3><div class="scroll">${table(
    ['回合起点', '回合时长', '挥拍候选', '局数', '比分', '分差 A−B'],
    group.map((r) => {
      const s = r.score.after;
      return [
        atButton(Math.ceil(r.start * 30), clock(r.start)),
        `<div title="${r.duration} 秒" class="tempo"><span style="width:${(100 * r.duration) / max}%"></span>${r.duration}s</div>`,
        r.contacts ?? '—',
        s.games.join(':'),
        `${s.a}:${s.b}${s.unknown ? ' *' : s.estimated ? ' ≈' : ''}`,
        s.unknown ? '—' : s.a - s.b,
      ];
    }),
  )}</div>`;
  el('insightBody').innerHTML = text;
}
function chooseClips() {
  if (!reportData) return;
  const preset = el('preset').value;
  let choices = reportData.rallies.map((r, i) => ({ ...r, i }));
  if (preset === 'length' || preset === 'hits')
    choices = choices
      .filter((r) => preset === 'length' || r.contacts)
      .sort((a, b) => (preset === 'length' ? b.duration - a.duration : b.contacts - a.contacts))
      .slice(0, 3);
  else
    choices = choices.filter((r) =>
      preset === 'attack'
        ? r.shots.some((s) => s.kind === '下压')
        : r.score.team === preset && !!rows()[r.i].winner,
    );
  const selected = new Set(choices.map((r) => r.i));
  el('clipList').innerHTML = rows()
    .map(
      (_, i) =>
        `<label><input type="checkbox" value="${i}" ${selected.has(i) ? 'checked' : ''}> #${i + 1}</label>`,
    )
    .join('');
}
async function loadInsights() {
  const version = ++requestId;
  reportData = null;
  launches = [];
  el('insightBody').textContent = '计算本场复盘…';
  el('clipList').replaceChildren();
  try {
    const [result, library] = await Promise.all([api(id + '/insights'), api('api')]);
    if (version !== requestId) return;
    reportData = result;
    launches = result.rallies.flatMap((r) => r.shots).sort((a, b) => a.frame - b.frame);
    dirty = true;
    el('scope').replaceChildren(
      new Option('全场', 'all'),
      ...rows().map((_, i) => new Option(`第 ${i + 1} 回合`, i)),
    );
    el('athlete').replaceChildren(
      ...Array.from({ length: result.players }, (_, i) => new Option(playerLabel(i), i)),
    );
    el('athlete').hidden = !result.players;
    renderInsights();
    chooseClips();
    el('historyRows').innerHTML = table(
      ['录像', '模式', '原片时长', '回合', '末局比分（含估分）'],
      library.map((r, i) => [
        '',
        r.doubles ? '双打' : '单打',
        clock(r.duration),
        r.count,
        r.score
          ? `${r.score.a}:${r.score.b}${r.score.unknown ? ' *' : r.score.estimated ? ' ≈' : ''}`
          : '—',
      ]),
    );
    el('historyRows')
      .querySelectorAll('tbody tr')
      .forEach((tr, i) => {
        tr.cells[0].textContent = library[i].name;
        tr.onclick = () => run(() => load(library[i].id));
      });
  } catch (e) {
    if (version === requestId) el('insightBody').textContent = '报告暂不可用：' + e.message;
  }
}
// Launch speed label on the main video: shown for ~1.1 s after each candidate hit.
let launches = [];
function drawLaunch(c, f, r) {
  const shot =
    mode || !$('speedTag').classList.contains('on')
      ? null
      : launches.findLast((q) => q.frame <= f && f - q.frame <= 33 && q.frame >= r.start * 30);
  // Fixed card under the rally badge (top right), not floating next to the shuttle.
  const tag = el('launch');
  tag.hidden = !shot;
  if (!shot) return;
  const known = typeof shot.launch === 'number';
  tag.classList.toggle('unknown', !known);
  tag.style.opacity = Math.min(1, (34 - (f - shot.frame)) / 8);
  tag.style.borderLeft = '3px solid ' + teamColor(shot.player);
  tag.replaceChildren(
    document.createTextNode(playerLabel(shot.player) + ' 初速'),
    Object.assign(document.createElement('b'), { textContent: known ? shot.launch : '—' }),
    Object.assign(document.createElement('small'), { textContent: known ? 'km/h' : '' }),
  );
}
el('scope').onchange = el('athlete').onchange = renderInsights;
el('preset').onchange = chooseClips;
el('clipList').onchange = () => (el('preset').value = 'custom');
el('insightBody').onclick = (e) => {
  const f = e.target.dataset.frame;
  if (f === undefined) return;
  video.pause();
  seek(+f / 30);
  el('stage').scrollIntoView({ block: 'center' });
};
el('montage').onclick = () => {
  const selected = [...el('clipList').querySelectorAll(':checked')].map((b) => +b.value);
  if (!selected.length) return notify('请选择回合');
  run(async () => {
    busy('正在按原顺序剪辑…');
    await api(id + '/montage', JSON.stringify(selected));
    location.href = `/${id}/clips.mp4`;
  });
};
el('print').onclick = () => window.print();
el('download').onclick = () => {
  if (!reportData) return;
  const a = document.createElement('a'),
    content = el('insightBody').cloneNode(true);
  const name = document.createElement('h2');
  name.textContent = data.name;
  content.prepend(name);
  content.querySelectorAll('button').forEach((b) => (b.disabled = true));
  const html =
    '<!doctype html><html lang="zh"><meta charset="utf-8"><title>ShuttleVision</title><style>body{font:16px/1.6 system-ui;max-width:920px;margin:30px auto;padding:14px}table{width:100%;text-align:left}td{border-bottom:1px solid #ddd}.matrix{display:grid;grid-template-columns:repeat(3,1fr)}button:disabled{color:black;padding:8px}small{margin-right:15px}.maps,.numbers{display:grid;grid-template-columns:repeat(2,1fr);gap:18px}</style>' +
    content.outerHTML +
    '</html>';
  a.href = URL.createObjectURL(new Blob([html], { type: 'text/html' }));
  a.download = 'ShuttleVision-report.html';
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 3000);
};
