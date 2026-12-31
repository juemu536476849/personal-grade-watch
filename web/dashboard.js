const date = new Intl.DateTimeFormat('zh-CN', {
  month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
});
const when = value => value ? date.format(new Date(value)) : '尚无记录';

function node(tag, text, className = '') {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = className;
  return el;
}

function changeText(c) {
  if (c.kind === 'added') return `新增 · 成绩 ${c.after?.score || '—'}`;
  if (c.kind === 'removed') return `移出成绩表 · 原成绩 ${c.before?.score || '—'}`;
  const parts = [];
  const labels = {score: '成绩', credits: '学分', usual: '平时', final: '期末', status: '构成'};
  for (const key of ['score', 'credits', 'usual', 'final', 'status']) {
    const left = c.before?.[key] || '—', right = c.after?.[key] || '—';
    if (left !== right) parts.push(`${labels[key]} ${left} → ${right}`);
  }
  return parts.join('；') || '课程信息有更新';
}

export function createDashboard($, command) {
  let data, fingerprint, limit = 60, notice, expiry;

  function message(text, failed = false) {
    clearTimeout(expiry);
    notice = node('p', text, failed ? 'error' : '');
    expiry = setTimeout(() => { notice?.remove(); notice = null; }, 5000);
    if (data) render(data, false);
  }

  function tab(history) {
    $('history').hidden = !history;
    $('records').hidden = history;
    $('scores').setAttribute('aria-pressed', String(!history));
    $('updates').setAttribute('aria-pressed', String(history));
    $('export').hidden = history || !data?.grades.length;
  }

  function reset() {
    fingerprint = null;
    $('query').value = $('term').value = '';
    limit = 60;
    tab(false);
  }

  function grades() {
    const query = $('query').value.trim().toLowerCase(), term = $('term').value;
    const rows = data.grades.filter(g => (!term || g.term === term) && (g.name + ' ' + g.code).toLowerCase().includes(query));
    $('grades').replaceChildren(...rows.slice(0, limit).map(g => {
      const row = node('tr', '');
      const name = node('td', g.name);
      if (g.code) name.append(node('small', g.code));
      row.append(name, node('td', g.term || '—'), node('td', g.credits || '—'), node('td', g.score));
      return row;
    }));
    $('empty').hidden = Boolean(rows.length);
    $('empty').textContent = data.grades.length
      ? '没有匹配的课程，换个关键词或学期试试。'
      : data.busy ? '正在读取成绩…' : '还没有成绩。请检查设置后点「立即检查」。';
    $('more').hidden = rows.length <= limit;
    $('more').textContent = `显示更多（剩余 ${Math.max(0, rows.length - limit)} 门）`;
    $('scores').textContent = `成绩单 · ${data.grades.length}`;
  }

  function history() {
    const changes = data.changes;
    $('updates').textContent = `变化记录 · ${changes.length}`;
    $('history').replaceChildren(...changes.map(c => {
      const item = node('article', '', 'update');
      const left = node('div', '');
      const title = node('div', c.name, 'name');
      const meta = node('span', [c.term, when(c.at)].filter(Boolean).join(' · '), 'detail');
      left.append(title, meta);
      item.append(left, node('strong', changeText(c)));
      return item;
    }));
    if (!changes.length) $('history').append(node('p', '还没有确认的变化。首次读取只保存当前成绩作为基线。', 'muted'));
    if (changes.length === 100) $('history').append(node('p', '仅显示最近 100 条变化。', 'muted'));
  }

  function artifacts(list) {
    if (!list.length) {
      $('artifacts').replaceChildren(node('p', '还没有归档文件。完成一次成功检查后会自动生成。', 'muted'));
      return;
    }
    $('artifacts').replaceChildren(...list.map(a => {
      const link = node('a', '', 'artifact');
      link.href = '/api/artifact/' + encodeURIComponent(a.key);
      link.download = a.name;
      const text = node('span', '');
      text.append(node('b', a.label), node('small', `${(a.bytes / 1024).toFixed(1)} KB · ${when(a.updated_at)}`));
      link.append(text, node('span', '↓', 'arrow'));
      return link;
    }));
  }

  function render(s, disabled) {
    data = s;
    $('state').textContent = !s.configured ? '需要配置账号' : s.busy ? '正在检查成绩' : s.running ? '监控中' : '监控未开启';
    $('toggle').textContent = s.running ? '暂停监控' : '开启监控';
    $('toggle').disabled = disabled || (!s.running && (s.busy || !s.configured));
    $('check').disabled = disabled || s.busy || !s.configured;
    $('check').textContent = s.busy ? '检查中…' : '立即检查';
    const interval = s.interval_seconds % 60 ? `${s.interval_seconds} 秒` : `${s.interval_seconds / 60} 分钟`;
    $('origin').textContent = `每 ${interval}检查 · 连续 ${s.confirm_rounds} 次确认 · ${s.notification.enabled ? '邮件通知已开启' : '邮件通知关闭'}`;
    $('last').textContent = '上次成功：' + when(s.last_checked);
    $('next').textContent = s.running
      ? '下次检查：' + (s.busy || !s.next_check ? '检查后安排' : when(s.next_check))
      : '开启监控后自动检查';
    const messages = notice ? [notice] : [];
    if (s.last_error) messages.push(node('p', s.last_error, 'error'));
    if (s.notification.last_error) messages.push(node('p', s.notification.last_error, 'error'));
    if (s.pending_count) {
      messages.push(node('p', `发现变化，已确认 ${s.pending_count}/${s.pending_required} 次。可点「立即检查」再次核对。`, 'warn'));
    } else if (s.changes.length) {
      const last = s.changes[0];
      const text = node('div', '', 'info');
      text.append(node('span', `最近变化：${last.name}　${changeText(last)}`));
      const view = node('button', '查看记录', 'link');
      view.onclick = () => tab(true);
      text.append(view);
      messages.push(text);
    }
    $('news').replaceChildren(...messages);
    const key = JSON.stringify([s.grades, s.changes, s.busy, s.artifacts, s.configured]);
    if (key === fingerprint) return;
    fingerprint = key;
    $('export').textContent = '下载 CSV';
    $('export').hidden = !$('history').hidden || !s.grades.length;
    const terms = [...new Set(s.grades.map(g => g.term).filter(Boolean))].reverse();
    const old = $('term').value;
    $('term').replaceChildren(new Option('全部学期', ''), ...terms.map(t => new Option(t, t)));
    if (terms.includes(old)) $('term').value = old;
    grades();
    history();
    artifacts(s.artifacts);
  }

  $('query').oninput = $('term').onchange = () => { limit = 60; grades(); };
  $('more').onclick = () => { limit += 60; grades(); };
  $('scores').onclick = () => tab(false);
  $('updates').onclick = () => tab(true);
  $('check').onclick = () => command('check');
  $('toggle').onclick = () => command(data.running ? 'stop' : 'start');
  return {render, reset, message};
}
