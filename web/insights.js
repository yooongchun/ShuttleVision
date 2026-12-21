'use strict';
// Single report for the selected rallies; the player picker also controls the video overlay.
let reportData = null, requestId = 0, launches = [];

function metricGrid(metrics, key, title, unit) {
  const bins = Array.from({ length: 9 }, (_, i) => metrics.flatMap((m) => m[key][i]));
  const max = Math.max(1, ...bins.map((bin) => bin.length));
  const cells = bins.map((bin, i) => {
    const zone = ['前', '中', '后'][Math.floor(i / 3)] + ['左', '中', '右'][i % 3];
    const value = unit === '秒' ? (bin.length / fps()).toFixed(1) : bin.length;
    const target = bin.length ? `data-frame="${bin[0]}"` : 'disabled';
    return `<button ${target} title="${zone} · ${value}${unit}" style="background:rgba(21,126,155,${0.08 + 0.8 * bin.length / max})">${zone} ${value}</button>`;
  });
  return `<div><h3>${title} · ${unit}</h3><div class="matrix">${cells.join('')}</div></div>`;
}

function renderInsights() {
  if (!reportData || step() !== 5) return;
  const rallies = reportData.rallies;
  const player = pose ? $('heatPlayer').value : 'all';
  const all = player === 'all';
  const metrics = (r) => all ? r.players : r.players.filter((_, i) => i === +player);
  const shots = (r) => r.shots.filter((q) => all || q.player === +player);
  const who = !pose ? '已选回合' : all ? '全部球员' : playerLabel(+player);
  $('reportName').textContent = `${data.name} · ${who} · ${rallies.length} 段`;
  $('count').textContent = `${rallies.length} 段 · ${who}`;
  const duration = rallies.reduce((n, r) => n + r.duration, 0);
  const longest = Math.max(...rallies.map((r) => r.duration));
  const ms = rallies.flatMap(metrics);
  const events = rallies.flatMap(shots);
  const distance = (group) => group.reduce((n, m) => n + m.distance, 0);
  const seconds = ms.reduce((n, m) => n + m.seconds, 0);
  const observed = (group) => group.some((m) => m.frames > 0);
  const meters = (group) => group.some((m) => m.seconds > 0) ? `${distance(group).toFixed(1)} m` : '—';
  rallies.forEach((r, i) => {
    const group = metrics(r), cells = $('rows').children[i].cells;
    cells[2].textContent = observed(group) ? shots(r).length : '—';
    cells[3].textContent = meters(group);
  });
  const stats = [
    ['对抗总时长', clock(duration)], ['平均回合', `${(duration / rallies.length).toFixed(1)} 秒`],
    ['最长回合', `${longest.toFixed(1)} 秒`],
  ];
  if (observed(ms)) {
    stats.push(['击球次数（估算）', events.length], [all ? '合计跑动' : '跑动距离', meters(ms)],
      ['平均速度', seconds ? `${(distance(ms) / seconds).toFixed(2)} m/s` : '—'],
      ['峰值速度', seconds ? `${Math.max(...ms.map((m) => m.peak)).toFixed(1)} m/s` : '—']);
    const back = ms.flatMap((m) => m.returns);
    if (!data.doubles && back.length)
      stats.push(['单打回中率', `${Math.round(100 * back.filter((t) => t !== null).length / back.length)}%`]);
  }
  let html = `<div class="numbers">${stats.map(([label, value]) =>
    `<div><small>${label}</small><strong>${value}</strong></div>`).join('')}</div>`;
  if (observed(ms)) {
    if (seconds < 0.8 * duration * (all ? reportData.players : 1))
      html += '<p>部分时段未识别到球员，跑动距离可能偏低。</p>';
    html += `<div class="maps">${metricGrid(ms, 'bins', '站位分布', '秒')}${metricGrid(ms, 'hits', '击球时站位', '次')}</div>`;
    if (events.length) {
      html += '<h3>逐拍球路 · 估算</h3><div class="scroll"><table><thead><tr><th>时间</th><th>球员</th><th>球路</th><th>初速 km/h</th><th>均速 km/h</th><th>最高点 m</th><th>过网净空 m</th><th>飞行 s</th></tr></thead><tbody>';
      html += events.map((q) => `<tr><td><button data-frame="${q.frame}">${clock(q.frame / fps())}</button></td><td data-player="${q.player}"></td><td>${q.kind}</td><td>${q.launch ?? '—'}</td><td>${q.speed ?? '—'}</td><td>${q.height ?? '—'}</td><td>${q.clearance ?? '—'}</td><td>${q.seconds ?? '—'}</td></tr>`).join('');
      html += '</tbody></table></div>';
    }
  } else html += '<p>暂无有效运动数据，可在运动员分析页完成姿态识别。</p>';
  $('insightBody').innerHTML = html;
  $('insightBody').querySelectorAll('[data-player]').forEach((cell) => {
    cell.textContent = playerLabel(+cell.dataset.player);
  });
}

async function loadInsights() {
  const version = ++requestId;
  reportData = null;
  launches = [];
  $('print').disabled = true;
  $('reportName').textContent = '';
  $('insightBody').textContent = '正在生成报告…';
  try {
    const result = await api(id + '/insights');
    if (version !== requestId) return;
    reportData = result;
    launches = result.rallies.flatMap((r) => r.shots).sort((a, b) => a.frame - b.frame);
    dirty = true;
    renderInsights();
    $('print').disabled = false;
  } catch (e) {
    if (version === requestId) $('insightBody').textContent = '报告暂不可用：' + e.message;
  }
}

document.getElementById('insightBody').onclick = (e) => {
  const frame = e.target.dataset.frame;
  if (frame === undefined) return;
  video.pause();
  seek(+frame / fps());
  $('stage').scrollIntoView({ block: 'center' });
};
document.getElementById('print').onclick = () => window.print();
