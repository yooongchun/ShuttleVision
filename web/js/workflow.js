'use strict';
// data.rallies always contains the original timeline. Only replay/analysis use the selection.
const stepNames = ['', '回合识别', '回合筛选', '球路分析', '运动员分析', '综合复盘'];
let replayRows = [];
const step = () => data?.workflow.step;
const originalNumber = (r) => data.rallies.indexOf(r) + 1;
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
  const chosen = data.rallies.filter((r) => r.selected);
  const count = chosen.length;
  const done = (kind) => chosen.filter((r) => hasAnalysis(r, kind)).length;
  const balls = done('tracknet'), people = done('pose');
  const fast = chosen.filter((r) => hasAnalysis(r, 'opencv') || hasAnalysis(r, 'tracknet')).length;
  const status = ['', '＋ 新视频', wf.confirmed ? `已确认 ${count} 段` : '待确认',
    balls ? `精细 ${balls}/${count}` : fast ? `快速 ${fast}/${count}` : '可选',
    people ? `已分析 ${people}/${count}` : '可选', '回看与导出'];
  const complete = [false, false, wf.confirmed, count > 0 && (canEnhance ? balls : fast) === count, count > 0 && !!pose && people === count, false];
  for (const button of $('steps').children) {
    const n = +button.dataset.step;
    if (n === s) button.setAttribute('aria-current', 'step');
    else button.removeAttribute('aria-current');
    button.disabled = n > 2 && !wf.confirmed;
    button.dataset.complete = String(complete[n] && n !== s);
    button.querySelector('small').textContent = button.disabled ? '确认回合后开放' : status[n];
  }
  const kickers = ['', '', 'STEP 02 · 片段选择', 'STEP 03 · 球路分析', 'STEP 04 · 运动员分析', 'STEP 05 · 综合复盘'];
  $('stepKicker').textContent = kickers[s] || '';
  if ($('stepKicker')) $('stepKicker').hidden = s < 3;
  if ($('library').selectedOptions[0]) $('library').selectedOptions[0].textContent = `${data.name} · ${stepNames[s]}`;
  $('selection').hidden = s !== 2;
  $('workspace').hidden = s < 3;
  if (s < 3) return;
  const ballStep = s === 3, poseStep = s === 4, final = s === 5;
  const calibrated = !!data.corners;
  const ballReady = (canEnhance ? balls : fast) === count;
  const poseReady = !!pose && people === count;
  $('reportLink').hidden = $('export').hidden = $('lab').hidden = !final;
  $('disciplineLabel').hidden = !ballStep;
  $('discipline').value = data.doubles ? 'double' : 'single';
  $('courtActions').hidden = $('courtTip').hidden = !ballStep && calibrated;
  $('courtPanel').hidden = final;
  $('athletes').hidden = $('speedTag').hidden = !pose;
  $('enhance').hidden = !ballStep || ballReady;
  $('retryBall').hidden = !ballStep || !canEnhance || !balls;
  $('retryPose').hidden = !poseStep || !pose || !canPose;
  $('identity').hidden = !poseStep || !pose;
  $('runPose').hidden = !poseStep || !calibrated || !canPose || poseReady;
  $('nextStep').hidden = final;
  $('selectedCount').textContent = `已选 ${count} 段 · ${clock(chosen.reduce((a, r) => a + r.end - r.start, 0))}`;
  $('courtState').textContent = calibrated ? '✓ 已标定' : poseStep ? '需要标定' : '可选';
  $('courtState').className = 'statusPill ' + (calibrated ? 'done' : 'todo');
  $('courtTip').textContent = calibrated ? '标定适用于当前机位。重新标定后需重新分析姿态。' :
    '暂停在场线清晰的一帧，按远左、远右、近右、近左依次点选四角。';
  $('analysisState').textContent = ballStep ? `球路 · 已分析 ${canEnhance ? balls : fast}/${count}` : `姿态 · 已分析 ${people}/${count}`;
  let primary;
  if (ballStep) {
    $('stepTitle').textContent = ballReady ? '检查球路与落点' : '识别羽毛球轨迹';
    $('stepTip').textContent = ballReady ? '定位末拍后可手动标记落点。' : canEnhance ?
      '选择比赛类型，分析已选回合。仅看二维球路无需标定。' : '未安装精细模型，将使用快速识别。';
    $('nextStep').textContent = ballReady ? '下一步：运动员分析 →' : '跳过，去运动员分析 →';
    primary = ballReady ? 'nextStep' : 'enhance';
  } else if (poseStep) {
    $('stepTitle').textContent = poseReady ? '核对球员与跑位' : '识别运动员姿态';
    $('stepTip').textContent = !canPose && !pose ? '未安装姿态模型，可先跳过此步。' :
      !calibrated ? '先标定球场，再分析姿态。' : poseReady ? '暂停后点击人物可修改对应编号与姓名，开启移动轨迹查看本回合跑位。' :
      `按${data.doubles ? '双打' : '单打'}分析已选回合。更改人数请返回球路分析。`;
    $('nextStep').textContent = poseReady ? '下一步：综合复盘 →' : '跳过，去综合复盘 →';
    primary = poseReady || !canPose ? 'nextStep' : calibrated ? 'runPose' : 'calibrate';
  } else {
    $('stepTitle').textContent = '回看与导出';
    $('stepTip').textContent = '视频沿用当前实拍画面的叠加设置。纯净视频可在回合筛选页导出。';
    primary = 'export';
  }
  if (primary === 'calibrate') $('nextStep').before($('calibrate'));
  else $('courtActions').append($('calibrate'));
  for (const name of ['calibrate', 'enhance', 'runPose', 'nextStep', 'export'])
    $(name).classList.toggle('lime', name === primary);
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
  avatarPlanState = null;
  showStep(from < 3);
  window.scrollTo(0, 0);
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
function exportSelection(denoise = false) {
  return run(async () => {
    busy('准备导出…');
    await flushSelection();
    if (!data.rallies.some((r) => r.selected)) return notify('请至少选择一个回合');
    busy(denoise ? '按原视频顺序导出已选片段 · 音频降噪…' : '按原视频顺序导出已选片段…');
    await api(id + '/export', JSON.stringify({ denoise: Boolean(denoise) }), { 'X-Selected': '1' });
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
    avatarPlanState = null;
    showStep();
    notify('已保存分析结果');
  });
}
function editIdentities(focusSlot = null) {
  video.pause();
  const wf = data.workflow, n = data.doubles ? 4 : 2;
  let order = [...(current().identity || Array.from({ length: n }, (_, i) => i))];
  $('applyForm').textContent = '保存球员身份';
  $('formTitle').textContent = `球员身份 · 回合 #${originalNumber(current())}`;
  $('fields').innerHTML = `<p>按当前画面的近场 A / 远场 B 填写姓名。若编号追踪有误，交换位置即可保留同一人的累计数据。所有球员会一起纳入分析与统计。</p>
    <div id="assignments"></div><div class="flex"><button type="button" id="swapEnds">双方换边</button>
    ${data.doubles ? '<button type="button" id="swapNear">互换 A1/A2</button><button type="button" id="swapFar">互换 B1/B2</button>' : ''}</div>
    <label>应用到后续回合<input type="checkbox" id="applyNext"></label>`;
  const inputs = order.map(() => document.createElement('input'));
  inputs.forEach((input, i) => {
    input.value = wf.names[i];
    input.maxLength = 16;
    input.placeholder = slotLabel(i);
  });
  function renderOrder() {
    $('assignments').replaceChildren(...order.map((i, slot) => {
      const line = document.createElement('label');
      line.append(slotLabel(slot), inputs[i]);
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
      await configureFlow({ names, focus: null, uid: current().uid, order, following: $('applyNext').checked });
      rawPose = await api(id + '/players');
      undo = [];
      avatarPlanState = null;
      showStep();
    });
  };
  $('form').showModal();
  if (focusSlot !== null) inputs[focusSlot].focus();
}
function initFlow() {
  for (const b of $('steps').children) b.onclick = () => {
    if (b.dataset.step === '1') openImportDialog();
    else run(() => goStep(+b.dataset.step));
  };
  $('nextStep').onclick = () => run(() => goStep(step() + 1));
  $('reportLink').onclick = () => {
    $('reportTitle').focus({ preventScroll: true });
    $('lab').scrollIntoView({ block: 'start' });
  };
  $('enhance').onclick = () => inferSelection(canEnhance ? 'tracknet' : 'opencv');
  $('retryBall').onclick = () => inferSelection('tracknet', true);
  $('runPose').onclick = () => inferSelection('pose');
  $('retryPose').onclick = () => inferSelection('pose', true);
  $('identity').onclick = () => editIdentities();
  $('discipline').onchange = () => update((t) => t.doubles = $('discipline').value === 'double');
}
