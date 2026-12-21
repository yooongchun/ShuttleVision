'use strict';
// data.rallies always contains the original timeline. Only replay/analysis use the selection.
const stepNames = ['', '回合识别', '回合筛选', '球路分析', '运动员分析', '综合复盘'];
let replayRows = [];
const step = () => data?.workflow.step;
const showScores = () => step() === 5 && data.workflow.scoring;
const originalNumber = (r) => data.rallies.indexOf(r) + 1;
const slotAt = (r, player) => r.identity ? r.identity.indexOf(player) : player;
const slotLabel = (slot) => (slot % 2 ? 'B' : 'A') + (data.doubles ? (slot < 2 ? '1' : '2') : '');
function hasAnalysis(r, kind) {
  const span = data.workflow.coverage[kind]?.[r.uid];
  return span && span[0] <= r.start && span[1] >= r.end;
}
function clipBounds(i) {
  const r = rows()[i], pad = data.workflow.padding;
  return [
    Math.max(r.start - pad, i ? (rows()[i - 1].end + r.start) / 2 : 0),
    Math.min(r.end + pad, rows()[i + 1] ? (r.end + rows()[i + 1].start) / 2 : data.duration),
  ];
}
function flowControls() {
  const s = step(), wf = data.workflow;
  for (const b of $('steps').children) {
    if (+b.dataset.step === s) b.setAttribute('aria-current', 'step');
    else b.removeAttribute('aria-current');
    b.disabled = +b.dataset.step > 2 && !wf.confirmed;
  }
  if ($('library').selectedOptions[0]) $('library').selectedOptions[0].textContent = `${data.name} · ${stepNames[s]}`;
  $('export').hidden = s !== 5;
  $('detected').hidden = s !== 1;
  $('selection').hidden = s !== 2;
  $('workspace').hidden = s < 3;
  if (s === 1) {
    const all = data.rallies, durations = all.map((r) => r.end - r.start);
    $('detectedSummary').textContent = `${data.name} · ${clock(data.duration)} · ${all.length} 段 · 10 秒以上 ${durations.filter((t) => t >= 9.999999).length} 段 · 最长 ${Math.max(...durations).toFixed(1)} 秒`;
  }
  if (s < 3) return;
  $('workspace').classList.toggle('noScore', !showScores());
  $('workspace').classList.toggle('finalStep', s === 5);
  $('score').hidden = !showScores();
  $('scoreMode').hidden = s !== 5;
  $('scoreMode').value = wf.scoring ? 'match' : 'clips';
  $('discipline').hidden = s === 5;
  $('discipline').value = data.doubles ? 'double' : 'single';
  $('tracking').hidden = s !== 3;
  $('athletes').hidden = s === 3 || (s === 5 && !pose);
  $('speedTag').hidden = s === 3 || !pose;
  $('lab').hidden = s !== 5;
  $('runPose').hidden = $('retryPose').hidden = $('identity').hidden = s !== 4;
  $('identity').disabled = !pose;
  $('runPose').textContent = !canPose ? '未安装姿态模型' : '分析已选姿态';
  $('engine').options[0].disabled = !canEnhance;
  if (!canEnhance) $('engine').value = 'opencv';
  $('retryBall').disabled = !canEnhance || $('engine').value !== 'tracknet';
  $('retryPose').disabled = !canPose || !data.corners;
  $('nextStep').hidden = s === 5;
  $('nextStep').textContent = s === 3 ? '运动员分析 →' : '综合复盘 →';
  $('selectedCount').textContent = `已选 ${rows().length} 段 · ${clock(rows().reduce((a, r) => a + r.end - r.start, 0))}`;
  $('stepTip').textContent = s === 3 ? '二维球路无需标定。可直接进入运动员分析。' : s === 4 ?
    (data.corners ? '分析后暂停并点击人物，可确认身份或标记自己。' : '请先在右侧标定球场，再分析姿态。') :
    (wf.scoring ? '计分含估算，请人工复核。' : '仅复盘已选片段，不累计比赛比分。');
}
function showStep(restart = false) {
  const prior = current()?.uid;
  video.pause();
  cancel();
  replayRows = data.rallies.filter((r) => r.selected);
  idx = Math.max(0, replayRows.findIndex((r) => r.uid === prior));
  if (step() < 3) flowControls();
  if (step() === 2) selectionUI.show();
  else selectionUI.hide();
  if (step() < 3) {
    requestId++;
    return;
  }
  refresh();
  if (restart || prior !== current().uid) goto(idx);
}
async function configureFlow(options) {
  data = await api(id + '/workflow', JSON.stringify(options));
}
async function goStep(target, confirm = false) {
  if (step() === target) return;
  const from = step();
  busy('保存当前步骤…');
  if (from === 2) await flushSelection();
  if (target > 2 && !data.workflow.confirmed && !confirm) return notify('请在回合筛选页确认所选片段');
  if (target > 2 && !data.rallies.some((r) => r.selected)) return notify('请至少选择一个回合');
  if (from < 4 && target >= 4) rawPose = await api(id + '/players');
  await configureFlow({ step: target, confirm, revision: data.workflow.revision });
  undo = [];
  showStep(from < 3);
}
async function flushSelection() {
  if (!await selectionUI.flush()) throw Error('修改尚未保存，请重试保存后再离开');
}
async function saveSelection(rallies) {
  const saved = await api(id + '/selection', JSON.stringify({ rallies, revision: data.workflow.revision }));
  Object.assign(data, saved);
  flowControls();
  return data;
}
function confirmSelection() {
  return run(() => goStep(3, true));
}
function exportSelection() {
  return run(async () => {
    busy('准备导出…');
    await flushSelection();
    if (!data.rallies.some((r) => r.selected)) return notify('请至少选择一个回合');
    busy('按原视频顺序导出已选片段…');
    await api(id + '/export', '', { 'X-Selected': '1' });
    location.href = `/${id}/rallies.mp4`;
  });
}
function inferSelection(kind, single = false) {
  return run(async () => {
    const force = single ? current().uid : null;
    busy('准备分析已选回合…');
    const job = await api(id + '/infer', JSON.stringify({ kind, force }));
    await waitJob(job);
    data = await api(id + '/analysis');
    rawPose = step() >= 4 ? await api(id + '/players') : null;
    undo = [];
    showStep();
    notify('已保存分析结果');
  });
}
function editIdentities(person = null) {
  video.pause();
  const wf = data.workflow, n = data.doubles ? 4 : 2;
  let order = [...(current().identity || Array.from({ length: n }, (_, i) => i))];
  $('formTitle').textContent = `球员身份 · 回合 #${originalNumber(current())}`;
  $('fields').innerHTML = `<p>按当前画面的近场 A / 远场 B 填写姓名。若编号追踪有误，交换位置即可保留同一人的累计数据。</p>
    <div id="assignments"></div><div class="flex"><button type="button" id="swapEnds">双方换边</button>
    ${data.doubles ? '<button type="button" id="swapNear">互换 A1/A2</button><button type="button" id="swapFar">互换 B1/B2</button>' : ''}</div>
    <label>应用到后续回合<input type="checkbox" id="applyNext"></label>`;
  const inputs = order.map(() => document.createElement('input'));
  const focus = order.map(() => document.createElement('input'));
  inputs.forEach((input, i) => {
    input.value = wf.names[i];
    input.maxLength = 16;
    input.placeholder = slotLabel(i);
    focus[i].type = 'radio';
    focus[i].name = 'focus';
    focus[i].checked = (person ?? wf.focus) === i;
    focus[i].setAttribute('aria-label', '标记为自己');
  });
  function renderOrder() {
    $('assignments').replaceChildren(...order.map((i, slot) => {
      const line = document.createElement('label');
      line.append(slotLabel(slot), inputs[i], '我', focus[i]);
      return line;
    }));
  }
  $('swapEnds').onclick = () => { order = order.map((_, i) => order[i ^ 1]); renderOrder(); };
  if (data.doubles) {
    $('swapNear').onclick = () => { [order[0], order[2]] = [order[2], order[0]]; renderOrder(); };
    $('swapFar').onclick = () => { [order[1], order[3]] = [order[3], order[1]]; renderOrder(); };
  }
  renderOrder();
  $('form').returnValue = '';
  $('form').onclose = () => {
    if ($('form').returnValue !== 'apply') return;
    run(async () => {
      busy('保存球员身份…');
      const names = [...wf.names];
      inputs.forEach((input, i) => names[i] = input.value.trim());
      const me = focus.findIndex((input) => input.checked);
      await configureFlow({ names, focus: me < 0 ? null : me, uid: current().uid, order, following: $('applyNext').checked });
      rawPose = await api(id + '/players');
      undo = [];
      showStep();
      if (me >= 0) $('heatPlayer').value = String(me);
    });
  };
  $('form').showModal();
  if (person !== null) inputs[person].focus();
}
function initFlow() {
  for (const b of $('steps').children) b.onclick = () => run(() => goStep(+b.dataset.step));
  $('toSelection').onclick = $('editClips').onclick = () => run(() => goStep(2));
  $('nextStep').onclick = () => run(() => goStep(step() + 1));
  $('backStep').onclick = () => run(() => goStep(step() - 1));
  $('engine').onchange = flowControls;
  $('enhance').onclick = () => inferSelection($('engine').value);
  $('retryBall').onclick = () => inferSelection('tracknet', true);
  $('runPose').onclick = () => inferSelection('pose');
  $('retryPose').onclick = () => inferSelection('pose', true);
  $('identity').onclick = () => editIdentities();
  $('discipline').onchange = () => update((t) => t.doubles = $('discipline').value === 'double');
  $('scoreMode').onchange = () => run(async () => {
    const scoring = $('scoreMode').value === 'match';
    $('scoreMode').value = data.workflow.scoring ? 'match' : 'clips';
    if (scoring && rows().length !== data.rallies.length) return notify('完整比赛需在筛选页选中所有回合，包括 10 秒以下的回合');
    busy('切换计分模式…');
    await configureFlow({ scoring });
    showStep();
  });
}
