import {createSetup} from './setup.js';
import {createDashboard} from './dashboard.js';

const $ = id => document.getElementById(id);
let page, status, online = false, sending = false, generation = 0, timer;
async function api(route, body) {
  let result;
  try {
    const response = await fetch('/api/' + route, body === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json', 'X-Grade-Watch': '1'},
      body: JSON.stringify(body)
    });
    result = await response.json();
  } catch {
    throw Error('无法连接本机程序。请检查启动窗口是否运行，重连后再试。');
  }
  if (!result.ok) throw Object.assign(Error(result.error), {field: result.field});
  return result.data;
}
function show(target, focus = true) {
  page = target;
  for (const name of ['welcome','editor','desk','loading']) $(name).hidden = target !== name;
  $('settings').hidden = target !== 'desk';
  $('home').hidden = target !== 'editor' || !hasDesk();
  if (focus) {
    window.scrollTo(0,0);
    ($(target).querySelector('h1[tabindex]') || $('main')).focus({preventScroll:true});
  }
}
const hasDesk = () => status?.configured || status?.baseline_ready || status?.running;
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
    dashboard.message({stop:'已请求停止监控', start:'已开启定时检查', check:'已请求检查'}[name]);
  } catch (err) {
    if (page === 'editor') setup.error(err);
    else dashboard.message(err.message, true);
  } finally {
    sending = false;
    await poll();
  }
}
const dashboard = createDashboard($,command);
const setup = createSetup($,api,show,home,async action => {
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
  dashboard.render(status,!online || sending);
  setup.lock(status,!online || sending);
  $('settings').disabled = !online || sending;
  $('pause').disabled = !online || sending;
  for (const button of document.querySelectorAll('[data-source]')) button.disabled = !online || sending;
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
    if (!page) show(hasDesk() ? 'desk' : 'welcome',false);
  } catch {
    if (ticket !== generation) return;
    online = false;
    $('loading').hidden = true;
  }
  $('offline').hidden = online;
  refreshUI();
  timer = setTimeout(poll,status?.busy ? 700 : 4000);
}
$('help').onclick = () => $('guide').showModal();
$('home').onclick = home;
$('retry').onclick = poll;
$('pause').onclick = () => command('stop');
$('settings').onclick = $('real').onclick = () => setup.open();
for (const b of document.querySelectorAll('[data-source]')) b.onclick = () => setup.open(b.dataset.source);
if (location.protocol === 'file:') $('loading').textContent = '请双击项目目录的 start.bat 启动，不要直接打开网页文件。';
else poll();
