'use strict';
const $ = id => document.getElementById(id);
const state = {data: null, selected: 0, loading: false};
const number = value => value !== '' && value != null && Number.isFinite(Number(value)) ? Number(value) : null;
const boolean = value => /^(true|1|yes)$/i.test(String(value)) ? true : /^(false|0|no)$/i.test(String(value)) ? false : null;
const fmt = value => number(value) === null ? '—' : new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2}).format(Number(value));
const normalized = value => String(value).toLocaleLowerCase('ru').trim();
const shown = value => value == null || value === '' ? '—' : String(value);
const date = value => new Date(value).toLocaleString('ru-RU', {timeZoneName: 'short'});
function node(tag, text, cls) { const result = document.createElement(tag); if (text != null) result.textContent = text; if (cls) result.className = cls; return result; }
function badge(text, cls) {return node('span', text, 'badge ' + (cls || ''));}
function successBadge(value) {const b = boolean(value); return b === true ? badge('Успех', 'good') : b === false ? badge('Неуспешно', 'bad') : badge('Нет оценки');}
function status(values) {
  if (boolean(values.deploy_failed) === true) return ['deploy_failed', 'Ошибка развёртывания', 'bad'];
  if (values.run_status === 'complete') return ['complete', 'Завершён', 'good'];
  if (values.run_status === 'incomplete') return ['incomplete', 'Незавершён', 'warn'];
  return ['unknown', shown(values.run_status === undefined ? 'Статус не указан' : values.run_status), ''];
}
async function getJSON(url) {
  const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(15000)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Сервер не смог прочитать данные');
  return data;
}
const runLabels = {running: 'Выполняется', pending: 'Промежуточные данные', stopped: 'Остановлен без итогового CSV', stale: 'Давно нет обновлений'};
function renderProgress(data) {
  const {dataset, current, records} = data;
  $('progressPanel').hidden = !dataset.partial;
  $('download').hidden = Boolean(dataset.partial);
  $('content').hidden = dataset.partial && !records.length;
  if (!dataset.partial) return;
  const live = dataset.state === 'running';
  const inactive = ['stopped', 'stale'].includes(dataset.state);
  $('progressTitle').textContent = 'Запуск ' + dataset.id;
  $('progressState').textContent = runLabels[dataset.state];
  $('progressState').className = 'badge ' + (live ? 'live' : inactive ? 'warn' : '');
  const total = dataset.total;
  $('progressBar').hidden = !total;
  $('progressBar').max = total || 1;
  $('progressBar').value = records.length;
  $('progressCount').textContent = 'Получено результатов — ' + records.length + (total ? ' из ' + total : '');
  $('progressStage').textContent = current ? (inactive ? 'Последний этап — ' : '') + current.stage : (inactive ? 'Запуск без сводки' : 'Ожидание следующего этапа');
  $('progressProblem').textContent = current ? current.problem + ' · попытка ' + current.attempt : '';
  $('progressNote').textContent = inactive
    ? 'Показаны последние доступные данные. Итоговый CSV отсутствует.'
    : (records.length ? 'Таблица пополняется после каждой проверки.' : 'Таблица появится после первой проверки.') + ' Скачать CSV можно будет после завершения запуска.';
}
async function load() {
  if (state.loading) return;
  state.loading = true; $('refresh').disabled = true; $('dataset').disabled = true;
  try {
    const previousRecord = state.data?.records[state.selected];
    const listing = await getJSON('/api/datasets');
    const newest = listing.datasets[0]?.id;
    if (!newest) throw new Error('Пока нет доступных запусков.');
    const requested = new URLSearchParams(location.search).get('dataset');
    const selected = listing.datasets.some(d => d.id === requested) ? requested : newest;
    const data = await getJSON('/api/results?dataset=' + encodeURIComponent(selected));
    $('dataset').replaceChildren(...listing.datasets.map((dataset, index) => {
      const label = dataset.partial ? runLabels[dataset.state] : index === 0 ? 'Свежий' : '';
      const option = node('option', dataset.id + (label ? ' · ' + label : '')); option.value = dataset.id; return option;
    }));
    $('dataset').value = selected;
    $('newRun').hidden = selected === newest;
    $('newRunText').textContent = 'Есть более свежий запуск ' + newest;
    $('openNew').href = '/?dataset=' + encodeURIComponent(newest);
    const sameDataset = state.data?.dataset.id === data.dataset.id;
    state.data = data;
    let restored = -1;
    if (sameDataset && previousRecord) restored = data.records.findIndex(r => r.index === previousRecord.index && r.values.problem_id === previousRecord.values.problem_id && r.values.attempt === previousRecord.values.attempt);
    state.selected = restored >= 0 ? restored : 0;
    $('sourceTime').textContent = (data.dataset.partial ? 'Последнее событие · ' : 'CSV изменён · ') + date(data.dataset.modified_at);
    $('updated').textContent = 'Проверено · ' + date(data.served_at);
    $('download').href = '/api/results.csv?dataset=' + encodeURIComponent(selected);
    $('error').hidden = !requested || requested === selected;
    $('error').textContent = $('error').hidden ? '' : 'Запрошенный запуск недоступен. Показан самый свежий запуск.';
    renderProgress(data);
    if (!$('content').hidden) {renderSummary(); renderRuns(); renderDetails();}
  } catch (error) {
    $('error').textContent = (state.data ? 'Не удалось обновить данные; ниже показан последний успешно загруженный результат. ' : '') + (error.name === 'TimeoutError' ? 'Сервер не ответил за 15 секунд.' : error.message);
    $('error').hidden = false;
  } finally {state.loading = false; $('refresh').disabled = false; $('dataset').disabled = !state.data;}
}
function renderSummary() {
  const values = state.data.records.map(record => record.values);
  $('total').textContent = values.length;
  $('completeCount').textContent = 'Завершено: ' + values.filter(v => status(v)[0] === 'complete').length;
  for (const [prefix, field] of [['diagnosis', 'Diagnosis.success'], ['mitigation', 'Mitigation.success']]) {
    const evaluated = values.filter(v => boolean(v[field]) !== null);
    $(prefix + 'Count').textContent = evaluated.length ? evaluated.filter(v => boolean(v[field])).length + ' / ' + evaluated.length : 'Нет оценки';
    $(prefix + 'Note').textContent = evaluated.length ? 'успешных / с оценкой; без оценки: ' + (values.length - evaluated.length) : 'Поле success не заполнено';
  }
  const unfinished = values.filter(v => ['incomplete','deploy_failed'].includes(status(v)[0])).length;
  $('incompleteCount').textContent = unfinished;
  $('incompleteNote').textContent = 'Без статуса: ' + values.filter(v => status(v)[0] === 'unknown').length;
}
function renderRuns() {
  const query = normalized($('search').value), filter = $('statusFilter').value;
  const rows = [];
  state.data.records.forEach((record, index) => {
    const v = record.values, s = status(v);
    if ((filter && filter !== s[0]) || !normalized(Object.values(v).join(' ')).includes(query)) return;
    const tr = node('tr', null, index === state.selected ? 'selected' : '');
    tr.append(node('td', shown(v.problem_id)), node('td', shown(v.attempt)));
    const sc = node('td'); sc.append(badge(s[1], s[2])); tr.append(sc);
    for (const key of ['Diagnosis.success','Mitigation.success']) {const td = node('td'); td.append(successBadge(v[key])); tr.append(td);}
    tr.append(node('td', fmt(v.TTL)), node('td', fmt(v.TTM)));
    const action = node('td'), button = node('button', index === state.selected ? 'Открыто' : 'Открыть');
    button.type = 'button'; button.setAttribute('aria-label', 'Открыть ' + shown(v.problem_id) + ', попытка ' + shown(v.attempt));
    button.addEventListener('click', () => {state.selected = index; renderRuns(); renderDetails(); $('details').scrollIntoView({behavior: 'smooth', block: 'start'});});
    action.append(button); tr.append(action); rows.push(tr);
  });
  $('runs').replaceChildren(...rows); $('noResults').hidden = rows.length > 0;
  $('resultCount').textContent = rows.length + ' из ' + state.data.records.length;
}
function kv(target, entries) {
  target.replaceChildren();
  for (const [label, value] of entries) {const term = node('dt', label), definition = node('dd'); if (value instanceof Node) definition.append(value); else definition.append(node('code', shown(value))); target.append(term, definition);}
}
function renderDetails() {
  const record = state.data.records[state.selected]; $('details').hidden = !record; if (!record) return;
  const v = record.values, s = status(v);
  $('detailTitle').textContent = shown(v.problem_id);
  $('detailMeta').textContent = 'Попытка ' + shown(v.attempt) + ' · набор ' + state.data.dataset.id + ' · ' + state.data.columns.length + ' полей';
  $('detailStatus').replaceChildren(badge(s[1], s[2]));
  let message = 'Для этой проверки нет полного итогового вердикта.', tone = '';
  if (s[0] === 'deploy_failed') {message = 'Развёртывание завершилось ошибкой. Оценки диагностики и исправления в этой записи отсутствуют.'; tone = 'error';}
  else if (s[0] === 'incomplete') {message = 'Прогон не завершён.' + (v.incomplete_reason ? ' Причина: ' + v.incomplete_reason : '') + (v.incomplete_stage ? ' Этап: ' + v.incomplete_stage : ''); tone = 'error';}
  else if (boolean(v['Diagnosis.success']) === true && boolean(v['Mitigation.success']) === true) {message = 'Диагностика и исправление успешны по оценкам в CSV.'; tone = 'success';}
  else if (s[0] === 'complete') {message = 'Прогон завершён. Диагностика: ' + (boolean(v['Diagnosis.success']) === true ? 'успешна' : boolean(v['Diagnosis.success']) === false ? 'неуспешна' : 'нет оценки') + '. Исправление: ' + (boolean(v['Mitigation.success']) === true ? 'успешно' : boolean(v['Mitigation.success']) === false ? 'неуспешно' : 'нет оценки') + '.'; tone = boolean(v['Diagnosis.success']) === false || boolean(v['Mitigation.success']) === false ? 'error' : '';}
  $('verdict').textContent = message; $('verdict').className = 'notice ' + tone;
  kv($('diagnosisMetrics'), [['Успех', successBadge(v['Diagnosis.success'])], ['Точность · accuracy', v['Diagnosis.accuracy']], ['Итоговый балл · composite_score', v['Diagnosis.composite_score']], ['Вердикт · judgment', v['Diagnosis.judgment']], ['TTL, с', fmt(v.TTL)], ['TTM, с', fmt(v.TTM)]]);
  $('dimensions').replaceChildren(...Object.entries(record.dimensions).map(([id, value]) => {const div = node('div', null, 'dimension'); div.append(node('code', id), node('span', value?.name ?? id), node('b', fmt(value?.score))); return div;}));
  for (const [target, key] of [['submission','Diagnosis.submission'], ['reasoning','Diagnosis.reasoning']]) {$(target).textContent = v[key] || ''; $(target + 'Block').hidden = !v[key];}
  kv($('parameters'), [['Успех исправления', successBadge(v['Mitigation.success'])], ['Причина', v['Mitigation.reason']], ['Класс ошибки', v['Mitigation.failure_class']], ['Сервис', record.mitigation_detail.service], ['Профиль развёртывания', v.deployment_profile], ['Попыток развёртывания', v.deploy_attempts], ['Доступ в интернет', v.internet_access], ['Заблокированных запросов', v.blocked_requests], ['Judge backend', v.judge_backend], ['Этап диагностики', v['phase.stage:diagnosis.outcome']], ['Этап исправления', v['phase.stage:mitigation.outcome']]]);
  const phases = state.data.columns.filter(key => key.startsWith('phase.') && key.endsWith('.duration_s') && number(v[key]) !== null && Number(v[key]) >= 0);
  const max = Math.max(1, ...phases.map(key => Number(v[key])));
  $('phases').replaceChildren(...phases.map(key => {const div = node('div', null, 'phase'), progress = node('progress'); progress.max = max; progress.value = Number(v[key]); progress.setAttribute('aria-label', key + ': ' + v[key] + ' с'); div.append(node('span', key.replace(/^phase\./,'').replace(/\.duration_s$/,''), 'phase-label'), progress, node('span', fmt(v[key]) + ' с', 'phase-value')); div.title = key + ': ' + v[key]; return div;}));
  if (!phases.length) $('phases').append(node('p', 'Длительности этапов не записаны.', 'muted'));
  const checks = record.checklist.filter(item => item && typeof item === 'object' && !Array.isArray(item));
  $('checklist').replaceChildren(...checks.map(item => {const tr = node('tr'), answer = node('td'); answer.append(badge(shown(item.answer), boolean(item.answer) === true ? 'good' : boolean(item.answer) === false ? 'bad' : '')); tr.append(node('td', shown(item.id)), answer, node('td', shown(item.evidence)), node('td', shown(item.confidence))); return tr;}));
  $('noChecklist').hidden = checks.length > 0;
  $('checklistCount').textContent = checks.length ? checks.filter(item => boolean(item.answer) === true).length + ' / ' + checks.length + ' пройдено' : '';
  $('checklistNote').textContent = checks.length ? 'Формулировки judge сохранены на языке источника' : 'Нет оценки в исходном CSV';
  renderFields();
}
function renderFields() {
  const record = state.data.records[state.selected]; if (!record) return;
  const query = normalized($('fieldSearch').value), rows = [];
  for (const key of state.data.columns) {
    const value = record.values[key] ?? '';
    if (!normalized(key + ' ' + value).includes(query)) continue;
    const tr = node('tr'), th = node('th', key); th.scope = 'row'; const td = node('td');
    if (value.length > 200) {const details = node('details'), summary = node('summary', 'Показать значение · ' + value.length + ' символов'); details.append(summary, node('pre', value)); td.append(details);}
    else td.textContent = value === '' ? 'Пусто' : value;
    tr.append(th,td); rows.push(tr);
  }
  $('raw').replaceChildren(...rows); $('fieldCount').textContent = rows.length + ' из ' + state.data.columns.length; $('noFields').hidden = rows.length > 0;
}
$('dataset').addEventListener('change', () => {
  const url = new URL(location.href);
  url.searchParams.set('dataset', $('dataset').value);
  history.replaceState(null, '', url);
  load();
});
$('refresh').addEventListener('click', () => load());
$('search').addEventListener('input', renderRuns); $('statusFilter').addEventListener('change', renderRuns); $('fieldSearch').addEventListener('input', renderFields);
$('print').addEventListener('click', () => window.print());
$('json').addEventListener('click', () => {const record = state.data?.records[state.selected]; if (!record) return; const blob = new Blob([JSON.stringify({dataset: state.data.dataset, record: record.values}, null, 2)], {type: 'application/json;charset=utf-8'}); const url = URL.createObjectURL(blob), a = node('a'); a.href = url; a.download = 'sre-record.json'; document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);});
let printDetails = [];
window.addEventListener('beforeprint', () => {printDetails = [...document.querySelectorAll('details')].map(d => d.open); document.querySelectorAll('details').forEach(d => d.open = true);});
window.addEventListener('afterprint', () => {document.querySelectorAll('details').forEach((d,i) => d.open = printDetails[i] ?? false);});
setInterval(() => {if ($('autoRefresh').checked && !document.hidden) load();}, 30000);
document.addEventListener('visibilitychange', () => {if ($('autoRefresh').checked && !document.hidden) load();});
load();
