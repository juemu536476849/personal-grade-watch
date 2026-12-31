const date = new Intl.DateTimeFormat('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'});
const when = value => value ? date.format(new Date(value)) : '尚无记录';
const source = {demo:'模拟成绩',csv:'本地 CSV',http:'教务网站'};
function node(tag, text, className='') {
  const el = document.createElement(tag);
  el.textContent = text;
  el.className = className;
  return el;
}
export function createDashboard($, command) {
  let data, fingerprint, limit = 60, notice, expiry;
  function message(text, failed = false) {
    clearTimeout(expiry);
    notice = node('p',text,failed ? 'error':'info');
    expiry = setTimeout(() => { notice?.remove(); notice = null; },5000);
  }
  function tab(history) {
    $('history').hidden = !history;
    $('records').hidden = history;
    $('scores').setAttribute('aria-pressed',String(!history));
    $('updates').setAttribute('aria-pressed',String(history));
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
    const rows = data.grades.filter(g => (!term || g.term === term) && (g.name+' '+g.code).toLowerCase().includes(query));
    $('grades').replaceChildren(...rows.slice(0,limit).map(g => {
      const row = node('tr','');
      const name = node('td',g.name);
      if (g.code) name.append(node('small',g.code));
      row.append(name,node('td',g.term || '—'),node('td',g.credits || '—'),node('td',g.score));
      return row;
    }));
    $('empty').hidden = !!rows.length;
    $('empty').textContent = data.grades.length ? '没找到匹配的课程，请调整学期或搜索词。' : data.busy ? '正在读取成绩…' : '还没有成绩。请检查来源后点「立即检查」。';
    $('more').hidden = rows.length <= limit;
    $('more').textContent = `显示更多（剩余 ${Math.max(0,rows.length-limit)} 门）`;
    $('scores').textContent = `成绩单 · ${rows.length}`;
  }
  function history() {
    const changes = data.changes;
    $('updates').textContent = `变化记录 · ${changes.length}`;
    $('history').replaceChildren(...changes.map(c => {
      const item = node('article','');
      const title = node('div',c.name);
      title.append(node('small',[c.term,when(c.at)].filter(Boolean).join(' · ')));
      let text = c.kind === 'added' ? `新增 ${c.after.score}` : c.kind === 'removed' ? `已移除 ${c.before.score}` : '';
      if (c.kind === 'updated') {
        const parts = [];
        if (c.before.score !== c.after.score) parts.push(`${c.before.score} → ${c.after.score}`);
        if (c.before.credits !== c.after.credits) parts.push(`学分 ${c.before.credits || '—'} → ${c.after.credits || '—'}`);
        text = parts.join('，');
      }
      item.append(title,node('strong',text));
      return item;
    }));
    if (!changes.length) $('history').append(node('p','还没有确认的变化。首次读取只保存当前成绩。'));
    if (changes.length === 100) $('history').append(node('p','仅显示最近 100 条变化。'));
  }
  function render(s, disabled) {
    data = s;
    const demo = s.source === 'demo';
    $('simulation').hidden = !demo;
    $('real').disabled = disabled;
    $('state').textContent = !s.configured ? '需要配置来源' : s.busy ? '正在检查成绩' : s.running ? '监控中' : '监控未开启';
    $('toggle').textContent = s.running ? '暂停监控' : '开启监控';
    $('toggle').disabled = disabled || (!s.running && (s.busy || !s.configured));
    $('check').disabled = disabled || s.busy || !s.configured;
    $('check').textContent = s.busy ? '检查中…' : '立即检查';
    const interval = s.interval_seconds % 60 ? s.interval_seconds+' 秒' : s.interval_seconds/60+' 分钟';
    $('origin').textContent = `${source[s.source]}　·　每 ${interval}检查　·　${!demo && s.notification.enabled ? '邮件已开' : '邮件关闭'}`;
    $('last').textContent = '上次成功　'+when(s.last_checked);
    $('next').textContent = s.running ? '下次检查　'+(s.busy || !s.next_check ? '检查后安排' : when(s.next_check)) : '开启监控后自动检查';
    const messages = notice ? [notice] : [];
    if (s.last_error) messages.push(node('p',s.last_error,'error'));
    if (s.notification.last_error) messages.push(node('p',s.notification.last_error,'error'));
    if (s.pending_count) messages.push(node('p',`发现变化，已确认 ${s.pending_count}/${s.pending_required} 次。可点「立即检查」再次核对。`,'warn'));
    else if (s.changes.length) {
      const last = s.changes[0];
      const text = node('div',`最近变化：${last.name}　${last.before?.score || '—'} → ${last.after?.score || '—'} `,'info');
      const view = node('button','查看记录','link');
      view.onclick = () => tab(true);
      text.append(view);
      messages.push(text);
    } else if (demo && s.grades.length) messages.push(node('p','点「立即检查」模拟一次成绩更新。','info'));
    $('news').replaceChildren(...messages);
    const key = JSON.stringify([s.grades,s.changes,s.busy,s.source]);
    if (key === fingerprint) return;
    fingerprint = key;
    $('export').textContent = demo ? '导出演示 CSV' : '导出全部 CSV';
    $('export').hidden = !$('history').hidden || !s.grades.length;
    const terms = [...new Set(s.grades.map(g => g.term).filter(Boolean))].reverse();
    const old = $('term').value;
    $('term').replaceChildren(new Option('全部学期',''),...terms.map(t => new Option(t,t)));
    if (terms.includes(old)) $('term').value = old;
    grades(); history();
  }
  $('query').oninput = $('term').onchange = () => { limit = 60; grades(); };
  $('more').onclick = () => { limit += 60; grades(); };
  $('scores').onclick = () => tab(false);
  $('updates').onclick = () => tab(true);
  $('check').onclick = () => command('check');
  $('toggle').onclick = () => command(data.running ? 'stop' : 'start');
  return {render,reset,message};
}
