import {createSetup} from './setup.js';
import {createDashboard} from './dashboard.js';

const $ = id => document.getElementById(id);
let page, status, online = false, sending = false, generation = 0, timer;

async function api(route, body) {
  let result;
  try {
    const response = await fetch('/api/' + route, body === undefined ? {} : {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Grade-Watch': '1'},
      body: JSON.stringify(body)
    });
    result = await response.json();
  } catch {
    throw Error('无法连接本机程序，请确认启动窗口仍在运行。');
  }
  if (!result.ok) throw Object.assign(Error(result.error), {field: result.field});
  return result.data;
}

const hasDesk = () => Boolean(status?.configured || status?.baseline_ready || status?.running);

function show(target, focus = true) {
  page = target;
  for (const name of ['welcome', 'editor', 'desk']) $(name).hidden = target !== name;
  $('loading').hidden = true;
  $('navSettings').hidden = target !== 'desk';
  $('navHome').hidden = target !== 'editor' || !hasDesk();
  if (focus) {
    window.scrollTo(0, 0);
    ($(target).querySelector('h1[tabindex]') || $('main')).focus({preventScroll: true});
  }
}

function home() {
  if (!setup.leave()) return;
  show(hasDesk() ? 'desk' : 'welcome');
}

async function command(name) {
  if (sending) return;
  sending = true;
  generation++;
  refreshUI();
  try {
    await api(name, {});
    const text = {stop: '已暂停监控', start: '已开始定时检查', check: '已开始检查成绩'}[name];
    if (page === 'desk') dashboard.message(text);
  } catch (err) {
    if (page === 'editor') setup.error(err);
    else dashboard.message(err.message, true);
  } finally {
    sending = false;
    await poll();
  }
}

const dashboard = createDashboard($, command);
const setup = createSetup($, api, show, home, async action => {
  dashboard.reset();
  show('desk');
  if (action) await command(action);
  else {
    dashboard.message('设置已保存。需要定时检查时，请开启监控。');
    await poll();
    if (!hasDesk()) show('welcome');
  }
});

function refreshUI() {
  if (!status) return;
  dashboard.render(status, !online || sending);
  setup.lock(status, !online || sending);
  $('navSettings').disabled = !online || sending;
  $('pause').disabled = !online || sending;
}

async function poll() {
  clearTimeout(timer);
  if (sending) return;
  const ticket = ++generation;
  try {
    const data = await api('status');
    if (ticket !== generation) return;
    status = data;
    online = true;
    if (!page) show(hasDesk() ? 'desk' : 'welcome', false);
  } catch {
    if (ticket !== generation) return;
    online = false;
    $('loading').hidden = true;
  }
  $('offline').hidden = online;
  refreshUI();
  timer = setTimeout(poll, status?.busy ? 700 : 4000);
}

$('navHelp').onclick = () => $('guide').showModal();
$('navHome').onclick = home;
$('retry').onclick = poll;
$('pause').onclick = () => command('stop');
$('navSettings').onclick = () => setup.open();
$('startSetup').onclick = () => setup.open();
if (location.protocol === 'file:') $('loading').textContent = '请双击项目目录的 start.bat 启动，不要直接打开网页文件。';
else poll();
