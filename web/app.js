'use strict';

const byId = (id) => document.getElementById(id);
const sourceLabels = { csv: '本地 CSV 文件', http: '教务网站', demo: '演示数据' };
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
const collator = new Intl.Collator('zh-CN', { numeric: true });
let snapshot = null;
let connected = false;
let action = '';
let pollTimer;
let statusRequest;
let revision = 0;
let gradesKey;
let changesKey;
let rows = [];
let settingsTicket = 0;
let settingsReady = false;
let settingsSaving = false;
let savedSettings = null;
let settingsOpener = null;
let requestedSource = '';
let manualCheckPending = false;

const settingsDialog = byId('settings-dialog');
const settingsForm = byId('settings-form');
const field = (name) => settingsForm.elements.namedItem(name);

function showText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

function showMessage(id, text, error = false) {
  const target = byId(id);
  showText(target, text);
  target.dataset.error = String(error);
  target.hidden = !text;
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function displayValue(value) {
  return value == null || value === '' ? '—' : String(value);
}

function dateText(value, fallback) {
  if (!value) return fallback;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? fallback : dateFormat.format(date);
}

async function request(path, body) {
  const writing = body !== undefined;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), writing ? 90000 : 12000);
  try {
    let response;
    try {
      response = await fetch(path, {
        method: writing ? 'POST' : 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller.signal,
        ...(writing ? { headers: { 'Content-Type': 'application/json', 'X-Grade-Watch': '1' }, body: JSON.stringify(body) } : {}),
      });
    } catch (error) {
      throw new Error(error.name === 'AbortError' ? '等待本机服务响应超时，请刷新状态后再试。' : '无法连接本机服务，请确认服务已启动。');
    }
    let result;
    try {
      result = await response.json();
    } catch (error) {
      throw new Error(error.name === 'AbortError' ? '读取本机服务响应超时。' : '本机服务返回了无法读取的响应。');
    }
    if (!response.ok || result?.ok !== true) {
      throw new Error(typeof result?.error === 'string' && result.error ? result.error : '本机服务未能完成操作。');
    }
    return result.data;
  } finally {
    clearTimeout(timer);
  }
}

function setUnavailable(element, unavailable) {
  element.setAttribute('aria-disabled', String(unavailable));
}

function renderStatus() {
  const state = snapshot;
  const label = byId('state-label');
  const status = byId('monitor-state');
  const checkButton = byId('check');
  const monitorButton = byId('toggle');
  const blocked = !state || !connected || !!action || settingsSaving;
  setUnavailable(checkButton, blocked || !!state?.busy);
  setUnavailable(monitorButton, blocked);
  showText(checkButton, action === 'check' || state?.busy ? '检查中…' : '立即检查');
  showText(monitorButton, action === 'start' ? '正在启动…' : action === 'stop' ? '正在停止…' : state?.running ? '停止监控' : '启动监控');

  if (!connected) {
    const waiting = !state && byId('connection-error').hidden;
    showText(label, waiting ? '正在连接' : state ? '连接中断' : '暂未连接');
    status.dataset.state = waiting ? 'idle' : 'stale';
  } else if (state.busy) {
    showText(label, '正在检查');
    status.dataset.state = 'busy';
  } else if (state.running) {
    showText(label, '监控运行中');
    status.dataset.state = 'running';
  } else {
    showText(label, state.configured ? '监控已停止' : '未设置来源');
    status.dataset.state = 'idle';
  }
  syncSettingsLock();
  if (!state) return;
  if (connected && manualCheckPending && !state.busy) {
    manualCheckPending = false;
    showMessage('action-message', state.last_error ? '' : '检查完成。');
  }

  const sourceLabel = Object.hasOwn(sourceLabels, state.source) ? sourceLabels[state.source] : '未知来源';
  showText(byId('source-summary'), state.configured ? `${sourceLabel} · 每 ${state.interval_seconds} 秒检查` : `${sourceLabel} · 未配置`);
  showText(byId('last-check'), dateText(state.last_checked, '尚未检查'));
  showText(byId('next-check'), state.running ? dateText(state.next_check, state.busy ? '检查完成后安排' : '等待安排') : '未安排');
  byId('demo-banner').hidden = state.source !== 'demo';
  byId('onboard').hidden = state.configured && state.baseline_ready;
  byId('configure').hidden = state.configured;
  byId('try-demo').hidden = state.configured;
  showText(byId('onboard-text'), state.configured ? '检查一次即可建立基线；之后才会记录变化。' : '先设置成绩来源，再检查一次，建立用于比较的基线。');
  const error = typeof state.last_error === 'string' ? state.last_error : '';
  showMessage('check-error', error ? (error.startsWith('检查失败') ? error : `检查失败：${error}`) : '');
  const mail = state.notification;
  showMessage('mail-warning', mail?.last_error ? `邮件通知失败：${mail.last_error}` : '');

  const newGradesKey = JSON.stringify(state.grades);
  if (gradesKey !== newGradesKey) {
    gradesKey = newGradesKey;
    rows = state.grades;
    updateTerms();
  }
  renderGrades();
  renderChanges();
}

function updateTerms() {
  const select = byId('grade-term');
  const selected = select.value;
  const terms = [...new Set(rows.filter((grade) => grade.term != null && grade.term !== '').map((grade) => String(grade.term)))];
  terms.sort((a, b) => collator.compare(b, a));
  const fragment = document.createDocumentFragment();
  fragment.append(new Option('全部学期', ''));
  for (const term of terms) fragment.append(new Option(term, term));
  select.replaceChildren(fragment);
  select.value = terms.includes(selected) ? selected : '';
}

let renderedRows = '';
function renderGrades() {
  if (!snapshot) return;
  const term = byId('grade-term').value;
  const query = byId('grade-query').value.trim().toLocaleLowerCase('zh-CN');
  const available = rows.length > 0;
  const matches = rows.filter((grade) => (!term || String(grade.term) === term) &&
    (!query || [grade.name, grade.code].some((value) => String(value ?? '').toLocaleLowerCase('zh-CN').includes(query))));
  byId('filters').hidden = !available;
  const exportLink = byId('export');
  exportLink.hidden = !available || !connected;
  showText(exportLink, snapshot.source === 'demo' ? '导出演示 CSV' : '导出 CSV');
  byId('grades-table').hidden = matches.length === 0;
  const emptyText = available ? '没有匹配的课程。试试其它学期或搜索词。' : snapshot.baseline_ready ? '本次未读取到成绩。' : '检查一次后显示成绩。';
  byId('grades-empty').hidden = matches.length > 0;
  showText(byId('grades-empty'), emptyText);

  const key = JSON.stringify(matches);
  if (key === renderedRows) return;
  renderedRows = key;
  const fragment = document.createDocumentFragment();
  for (const grade of matches) {
    const row = makeElement('tr');
    row.setAttribute('role', 'row');
    const course = makeElement('td', '', displayValue(grade.name));
    if (grade.code != null && grade.code !== '') course.append(makeElement('span', 'course-code', String(grade.code)));
    const score = makeElement('td');
    const scoreLabel = makeElement('span', 'mobile-label', '成绩');
    scoreLabel.setAttribute('aria-hidden', 'true');
    score.append(scoreLabel, displayValue(grade.score));
    const credits = makeElement('td');
    const creditsLabel = makeElement('span', 'mobile-label', '学分');
    creditsLabel.setAttribute('aria-hidden', 'true');
    credits.append(creditsLabel, displayValue(grade.credits));
    const cells = [course, makeElement('td', '', displayValue(grade.term)), score, credits];
    for (const cell of cells) cell.setAttribute('role', 'cell');
    row.append(...cells);
    fragment.append(row);
  }
  byId('grade-rows').replaceChildren(fragment);
}

const kindLabels = new Map([
  ['added', '新增成绩'], ['new', '新增成绩'], ['add', '新增成绩'],
  ['removed', '移除成绩'], ['deleted', '移除成绩'], ['remove', '移除成绩'],
  ['updated', '成绩更新'], ['changed', '成绩更新'], ['update', '成绩更新'], ['modified', '成绩更新'],
]);

function changeValue(value) {
  if (value !== null && typeof value === 'object') {
    const score = value.score == null || value.score === '' ? '' : `成绩 ${value.score}`;
    const credits = value.credits == null || value.credits === '' ? '' : `学分 ${value.credits}`;
    return [score, credits].filter(Boolean).join('，') || '—';
  }
  return displayValue(value);
}

function changeRow(change) {
  const row = makeElement('li', 'change-row');
  const details = makeElement('div');
  details.append(makeElement('span', 'change-name', displayValue(change.name)));
  if (change.term != null && change.term !== '') details.append(makeElement('span', 'muted', ` · ${change.term}`));
  const line = [kindLabels.get(change.kind) ?? '成绩变动'];
  if (change.before != null || change.after != null) line.push(`${changeValue(change.before)} → ${changeValue(change.after)}`);
  const clock = makeElement('time', 'change-time', dateText(change.at, '时间未知'));
  if (change.at) {
    const date = new Date(change.at);
    if (!Number.isNaN(date.getTime())) clock.dateTime = date.toISOString();
  }
  row.append(details, makeElement('p', 'change-values', line.join('：')), clock);
  return row;
}

function renderChanges() {
  const changes = snapshot.changes;
  byId('changes-empty').hidden = changes.length > 0;
  showText(byId('changes-empty'), snapshot.baseline_ready ? '暂无已确认的成绩变化。' : '建立基线后，在这里查看已确认的变化。');
  byId('change-list').hidden = changes.length === 0;
  byId('change-history').hidden = changes.length <= 5;
  const key = JSON.stringify(changes);
  if (changesKey === key) return;
  changesKey = key;
  const sorted = [...changes].sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
  byId('change-list').replaceChildren(...sorted.slice(0, 5).map(changeRow));
  byId('older-changes').replaceChildren(...sorted.slice(5).map(changeRow));
}

async function readStatus() {
  const generation = revision;
  try {
    const data = await request('/api/status');
    if (generation !== revision) return false;
    const listOfRecords = (list) => Array.isArray(list) && list.every((item) => item && typeof item === 'object' && !Array.isArray(item));
    if (typeof data?.running !== 'boolean' || typeof data?.configured !== 'boolean' || !listOfRecords(data.grades) || !listOfRecords(data.changes)) {
      throw new Error('本机服务返回的监控状态不完整。');
    }
    if (snapshot && snapshot.source !== data.source) {
      byId('grade-query').value = '';
      byId('grade-term').value = '';
      byId('change-history').open = false;
    }
    snapshot = data;
    connected = true;
    showMessage('connection-error', '');
    renderStatus();
    return true;
  } catch (error) {
    if (generation !== revision) return false;
    connected = false;
    showMessage('connection-error', `${error.message}${snapshot ? '下方保留最后一次收到的数据。' : '页面会自动重试。'}`);
    if (!snapshot) {
      showText(byId('source-summary'), '等待本机服务恢复。');
      showText(byId('changes-empty'), '尚未读取变化记录。');
      showText(byId('grades-empty'), '尚未读取成绩。');
    }
    renderStatus();
    return false;
  }
}

function scheduleStatus() {
  clearTimeout(pollTimer);
  if (action || settingsSaving || statusRequest) return;
  pollTimer = setTimeout(() => { void refreshStatus(); }, 3000);
}

async function refreshStatus() {
  clearTimeout(pollTimer);
  if (statusRequest) return statusRequest;
  statusRequest = readStatus();
  try {
    return await statusRequest;
  } finally {
    statusRequest = null;
    scheduleStatus();
  }
}

async function refreshAfterMutation() {
  if (statusRequest) await statusRequest;
  return refreshStatus();
}

async function monitorAction(kind) {
  if (!snapshot || !connected || action || settingsSaving || (kind === 'check' && snapshot.busy)) return;
  if (kind !== 'stop' && !snapshot.configured) {
    showMessage('action-message', '请先设置并保存成绩来源。');
    void openSettings('', byId(kind === 'check' ? 'check' : 'toggle'));
    return;
  }
  action = kind;
  revision += 1;
  clearTimeout(pollTimer);
  showMessage('action-message', '');
  renderStatus();
  let failure = '';
  try {
    await request(`/api/${kind}`, {});
  } catch (error) {
    failure = error.message;
  } finally {
    const refreshed = await refreshAfterMutation();
    action = '';
    if (failure) showMessage('action-message', failure, true);
    else if (!refreshed) {
      if (kind === 'check') manualCheckPending = true;
      showMessage('action-message', '操作已提交，等待状态更新。');
    }
    else if (kind === 'check') {
      manualCheckPending = snapshot.busy;
      showMessage('action-message', snapshot.busy ? '' : snapshot.last_error ? '' : '检查完成。');
    }
    else if (kind === 'start') showMessage('action-message', snapshot.running ? '已启动监控。' : '启动请求已提交。');
    else if (kind === 'stop') showMessage('action-message', snapshot.running ? '停止请求已提交。' : '已停止监控。');
    renderStatus();
    scheduleStatus();
  }
}

const settingStrings = ['source', 'csv_path', 'grade_url', 'login_url', 'cas_url', 'route', 'username', 'proxy', 'smtp_host', 'smtp_username', 'mail_to'];
const settingNumbers = ['interval_seconds', 'confirm_rounds', 'smtp_port'];

function settingsMessage(text, error = false) {
  const element = byId('settings-message');
  element.classList.toggle('error', error);
  showMessage('settings-message', text, error);
}

function syncSettingsLock() {
  if (!settingsDialog.open) return;
  const locked = !!snapshot?.running || !!snapshot?.busy || !!action;
  showMessage('settings-lock', locked ? '请先停止监控，并等待当前检查结束，再保存设置。' : '');
  byId('save-settings').disabled = !settingsReady || settingsSaving || locked;
}

function updateSettingsFields() {
  const source = field('source').value;
  const route = field('route').value;
  const csv = source === 'csv';
  const http = source === 'http';
  const login = http && route !== 'session';
  const cas = http && route === 'cas';
  const direct = http && route === 'direct';
  const mailEnabled = field('mail_enabled').checked;
  byId('csv-settings').hidden = !csv;
  byId('http-settings').hidden = !http;
  byId('session-help').hidden = !http || route !== 'session';
  byId('http-auth').hidden = !login;
  byId('cas-field').hidden = !cas;
  byId('login-field').hidden = !login;
  showText(byId('login-label'), cas ? '服务回调网址（CAS 地址不含 service 时必填）' : '登录网址');
  byId('advanced-details').hidden = !http;
  byId('demo-settings').hidden = source !== 'demo';
  byId('smtp-settings').hidden = !mailEnabled;
  byId('clear-password-row').hidden = !http || !savedSettings?.has_password;
  byId('clear-smtp-password-row').hidden = !mailEnabled || !savedSettings?.has_smtp_password;
  field('csv_path').required = csv;
  field('csv_path').disabled = !csv;
  field('grade_url').required = http;
  field('grade_url').disabled = !http;
  field('cas_url').required = cas;
  field('cas_url').disabled = !cas;
  field('login_url').required = direct;
  field('login_url').disabled = !login;
  field('username').required = login;
  field('username').disabled = !login;
  for (const key of ['smtp_host', 'smtp_port', 'smtp_username', 'mail_to']) {
    field(key).required = mailEnabled;
    field(key).disabled = !mailEnabled;
  }
  field('password').disabled = field('clear_password').checked;
  field('smtp_password').disabled = field('clear_smtp_password').checked;
  showText(byId('password-help'), savedSettings?.has_password ? '已有密码；更换登录目标或账号时请重填或清除。' : '也可从本机启动环境提供。');
  showText(byId('smtp-password-help'), savedSettings?.has_smtp_password ? '已有密码；更换发信服务器或账号时请重填或清除。' : '也可从本机启动环境提供。');
  showText(byId('mail-state'), mailEnabled ? '开启' : '关闭');
}

function fillSettings(data) {
  settingsForm.reset();
  savedSettings = data;
  for (const key of [...settingStrings, ...settingNumbers]) field(key).value = data[key] ?? '';
  field('mail_enabled').checked = data.mail_enabled === true;
  if (requestedSource) field('source').value = requestedSource;
  byId('mail-details').open = field('mail_enabled').checked;
  byId('advanced-details').open = false;
  updateSettingsFields();
}

async function loadSettings() {
  const ticket = ++settingsTicket;
  settingsReady = false;
  byId('settings-fields').disabled = true;
  byId('save-settings').disabled = true;
  byId('retry-settings').hidden = true;
  settingsMessage('正在读取设置…');
  try {
    const data = await request('/api/settings');
    if (ticket !== settingsTicket || !settingsDialog.open) return;
    if (!Object.hasOwn(sourceLabels, data?.source) || !['direct', 'cas', 'session'].includes(data?.route)) {
      throw new Error('本机服务返回的设置不完整。');
    }
    fillSettings(data);
    settingsReady = true;
    byId('settings-fields').disabled = false;
    syncSettingsLock();
    settingsMessage('');
  } catch (error) {
    if (ticket !== settingsTicket || !settingsDialog.open) return;
    settingsMessage(error.message, true);
    byId('retry-settings').hidden = false;
  }
}

async function openSettings(source, opener) {
  if (settingsDialog.open) return;
  requestedSource = source;
  settingsOpener = opener;
  const loading = loadSettings();
  settingsDialog.showModal();
  syncSettingsLock();
  byId('settings-title').focus();
  await loading;
}

function closeSettings() {
  if (!settingsSaving) settingsDialog.close();
}

async function saveSettings(event) {
  event.preventDefault();
  if (!settingsReady || settingsSaving || !settingsDialog.open) return;
  if (action || snapshot?.running || snapshot?.busy) {
    syncSettingsLock();
    return;
  }
  const body = {settings_revision: savedSettings.settings_revision};
  for (const key of settingStrings) body[key] = field(key).value.trim();
  for (const key of settingNumbers) body[key] = field(key).valueAsNumber;
  body.mail_enabled = field('mail_enabled').checked;
  const changesLogin = body.source === 'http' && body.route !== 'session';
  body.clear_password = changesLogin && field('clear_password').checked;
  body.password = changesLogin && !body.clear_password ? field('password').value : '';
  body.clear_smtp_password = body.mail_enabled && field('clear_smtp_password').checked;
  body.smtp_password = body.mail_enabled && !body.clear_smtp_password ? field('smtp_password').value : '';
  if (!body.mail_enabled && !Number.isInteger(body.smtp_port)) body.smtp_port = savedSettings.smtp_port;
  if (body.source === 'csv' && !body.csv_path) {
    settingsMessage('请填写本机 CSV 文件的完整路径。', true);
    field('csv_path').focus();
    return;
  }
  settingsSaving = true;
  revision += 1;
  clearTimeout(pollTimer);
  byId('settings-fields').disabled = true;
  byId('save-settings').disabled = true;
  byId('close-settings').disabled = true;
  settingsMessage('正在保存…');
  showMessage('action-message', '');
  renderStatus();
  let failure = '';
  try {
    await request('/api/settings', body);
    // Reconcile the displayed source with the backend before returning to the summary.
    await refreshAfterMutation();
  } catch (error) {
    failure = error.message;
  }
  settingsSaving = false;
  byId('close-settings').disabled = false;
  byId('settings-fields').disabled = false;
  byId('save-settings').disabled = false;
  if (failure) {
    settingsMessage(failure, true);
  } else {
    closeSettings();
    showMessage('action-message', '设置已保存。');
  }
  renderStatus();
  scheduleStatus();
}

byId('open-settings').addEventListener('click', (event) => { void openSettings('', event.currentTarget); });
byId('configure').addEventListener('click', (event) => { void openSettings('', event.currentTarget); });
byId('try-demo').addEventListener('click', (event) => { void openSettings('demo', event.currentTarget); });
byId('exit-demo').addEventListener('click', (event) => { void openSettings('csv', event.currentTarget); });
byId('close-settings').addEventListener('click', closeSettings);
byId('retry-settings').addEventListener('click', () => { void loadSettings(); });
settingsDialog.addEventListener('cancel', (event) => { if (settingsSaving) event.preventDefault(); });
settingsDialog.addEventListener('close', () => {
  settingsTicket += 1;
  field('password').value = '';
  field('smtp_password').value = '';
  savedSettings = null;
  const fallback = snapshot && connected ? byId('check') : byId('open-settings');
  (settingsOpener?.getClientRects().length ? settingsOpener : fallback).focus();
});
settingsForm.addEventListener('change', updateSettingsFields);
settingsForm.addEventListener('invalid', (event) => {
  const details = event.target.closest('details');
  if (details) details.open = true;
}, true);
settingsForm.addEventListener('submit', (event) => { void saveSettings(event); });
byId('check').addEventListener('click', () => { void monitorAction('check'); });
byId('toggle').addEventListener('click', () => { void monitorAction(snapshot?.running ? 'stop' : 'start'); });
byId('grade-term').addEventListener('change', renderGrades);
byId('grade-query').addEventListener('input', renderGrades);
void refreshStatus();
