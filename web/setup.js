const titles = {http:'连接教务网站', csv:'选择本地 CSV', demo:'体验演示'};
function schoolOrigin(value) {
  try {
    const u = new URL(value.trim());
    if (u.protocol === 'https:' && !u.username && !u.password && !value.includes('\\')) return u.origin;
  } catch { /* Show the error next to the input on submit. */ }
  return '';
}
const loginPath = '/jsxsd/xk/LoginToXk', gradePath = '/jsxsd/kscj/cjcx_list';
const hints = {
  campus:'复制教务网站地址即可。使用统一认证的同学，请改选标准 CAS。',
  direct:'适合直接在教务系统输入学号、密码的学校。仅支持兼容的直登表单。',
  cas:'登录时会跳到统一认证页？选择这项。仅支持标准 CAS 表单。',
  session:'仅在学校允许复用本人登录会话时使用。'
};

export function createSetup($,api,show,home,finish) {
  const form = $('form'), f = form.elements;
  let cfg, status, group, first, offline, busy = false, dirty = false, preview = false;
  let capabilities = {};
  function feedback(text = '', type = 'info') {
    $('feedback').textContent = text;
    $('feedback').className = type;
    $('feedback').hidden = !text;
    form.querySelectorAll('[aria-invalid]').forEach(el => el.removeAttribute('aria-invalid'));
  }
  function error(err) {
    feedback(err.message,'error');
    const field = f.route.value === 'campus' && ['grade_url','login_url'].includes(err.field) ? 'school' : err.field;
    const control = f.namedItem(field === 'interval_seconds' ? 'frequency' : field);
    if (control?.closest('details')) control.closest('details').open = true;
    if (control?.getClientRects().length && !preview) {
      control.setAttribute('aria-invalid','true');
      control.setAttribute('aria-describedby','feedback');
      control.focus();
    }
    $('feedback').scrollIntoView({block:'nearest'});
  }
  function lock(data, disabled) {
    status = data;
    offline = disabled;
    const blocked = status.running || status.busy;
    $('lock').hidden = !blocked || busy;
    $('lock').firstElementChild.textContent = status.running ? '修改前请先暂停监控。' : '检查结束后即可修改。';
    $('pause').hidden = !status.running;
    $('fields').disabled = busy || blocked || offline;
    for (const id of ['submit','once','erase']) $(id).disabled = $('fields').disabled || !cfg;
    for (const id of ['home','back','revise']) $(id).disabled = busy;
    for (const b of $('groups').children) b.disabled = busy;
  }
  async function task(message, job) {
    if (busy) return;
    busy = true;
    lock(status,offline);
    feedback(message);
    let failure;
    try { await job(); }
    catch (e) { failure = e; }
    finally {
      busy = false;
      lock(status,offline);
      if (failure) error(failure);
    }
  }
  function sync() {
    const source = f.source.value, route = f.route.value;
    for (const id of Object.keys(titles)) $(id).hidden = id !== source;
    $('session').hidden = route !== 'session';
    $('account').hidden = route === 'session';
    $('login').hidden = route === 'session' || route === 'campus';
    $('campus').hidden = route !== 'campus';
    $('gradeAddress').hidden = route === 'campus';
    const origin = schoolOrigin(f.school.value);
    $('destination').textContent = origin ? `账号和密码将提交至 ${origin}` : '';
    $('campus').querySelector('details').hidden = !origin;
    $('endpoints').textContent = origin ? `登录：${origin+loginPath}\n成绩：${origin+gradePath}` : '';
    $('cas').hidden = route !== 'cas';
    $('login').querySelector('span').textContent = route === 'cas' ? '服务回调网址' : '登录提交网址';
    $('login').querySelector('small').textContent = route === 'cas' ? '认证网址已含 service 时可留空，否则填写与成绩单同站的服务地址。' : '填写学校提供的登录表单提交地址，不一定是登录页网址。';
    $('routeHelp').textContent = hints[route];
    $('smtp').hidden = !f.mail_enabled.checked;
    $('clearMail').hidden = !cfg.has_smtp_password;
    $('testMail').disabled = cfg.source === 'demo';
    $('mailHint').textContent = cfg.source === 'demo' ? '演示不会发信。切到真实来源后，已开启的通知会生效。' : '只发送已确认的变化，不附完整成绩单。';
    $('draft').hidden = !(f.clear_password.checked || (route === 'session' && f.clear_session_cookie.checked));
    for (const k of ['password','smtp_password','session_cookie']) {
      f[k].disabled = f['clear_'+k].checked || !!cfg[k+'_from_env'];
      f[k].placeholder = cfg[k+'_from_env'] ? '由启动环境提供' : cfg['has_'+k] ? '留空沿用原值' : '';
    }
  }
  function populate() {
    form.reset();
    for (const el of form.querySelectorAll('[name]')) {
      if (el.type === 'checkbox') el.checked = !!cfg[el.name];
      else if (el.name in cfg) el.value = cfg[el.name] ?? '';
    }
    f.unit.value = cfg.interval_seconds % 60 ? '1' : '60';
    f.frequency.value = cfg.interval_seconds / Number(f.unit.value);
    if (first) f.source.value = first;
    const origin = schoolOrigin(cfg.grade_url);
    if (cfg.route === 'direct' && ((!cfg.grade_url && !cfg.login_url) ||
        (origin && cfg.login_url === origin+loginPath && cfg.grade_url === origin+gradePath))) {
      f.route.value = 'campus';
      f.school.value = origin;
    }
    $('advanced').open = $('privacy').open = false;
    $('privacy').hidden = !!first && !cfg.username && !cfg.grade_url && !cfg.mail_to && !cfg.csv_path;
    dirty = false;
    sync();
  }
  function section(name) {
    group = name;
    preview = false;
    $('fields').hidden = false;
    $('preview').hidden = $('once').hidden = true;
    for (const b of $('groups').children) {
      b.setAttribute('aria-pressed',String(b.dataset.group === group));
      $(b.dataset.group).hidden = b.dataset.group !== group;
    }
    $('submit').textContent = group === 'source' ? '验证并预览' : '保存设置';
    feedback();
  }
  async function open(chosen) {
    first = chosen;
    cfg = null;
    show('editor');
    $('editTitle').textContent = titles[first] || '监控设置';
    $('switch').hidden = $('groups').hidden = !!first;
    $('form').hidden = false;
    $('fields').hidden = $('preview').hidden = $('once').hidden = $('submit').hidden = true;
    await task('正在读取设置…',async () => {
      [cfg,capabilities] = await Promise.all([api('settings'),api('capabilities')]);
      populate();
      section('source');
      $('submit').hidden = false;
    });
    if (cfg && first === 'demo' && !$('fields').disabled) form.requestSubmit();
  }
  const discard = () => !dirty || confirm('放弃还没保存的修改？');
  function leave() {
    if (busy || !discard()) return false;
    form.reset();
    feedback();
    cfg = null;
    return true;
  }
  function invalid(field,message) { throw Object.assign(Error(message),{field}); }
  function values() {
    const body = {settings_revision:cfg.settings_revision};
    function take(...names) {
      for (const name of names) {
        const el = f[name];
        body[name] = el.type === 'checkbox' ? el.checked : el.type === 'number' ? Number(el.value) : el.type === 'password' ? el.value : el.value.trim();
      }
    }
    if (group === 'schedule') {
      take('confirm_rounds','auto_start');
      body.interval_seconds = Number(f.frequency.value) * Number(f.unit.value);
      if (!f.frequency.validity.valid || !Number.isInteger(body.interval_seconds) || body.interval_seconds < 60 || body.interval_seconds > 86400) invalid('frequency','请输入整分钟或整秒，间隔为 1 分钟到 24 小时。');
      if (!f.confirm_rounds.value || !f.confirm_rounds.validity.valid) invalid('confirm_rounds','确认次数应为 1 到 10 之间的整数。');
    } else if (group === 'mail') {
      take('mail_enabled','clear_smtp_password');
      if (body.mail_enabled) {
        take('smtp_host','smtp_port','smtp_username','smtp_password','mail_to');
        if (!body.mail_to || !f.mail_to.validity.valid) invalid('mail_to','请填写一个有效的收件邮箱。');
        if (!body.smtp_password && (!cfg.has_smtp_password || body.clear_smtp_password)) invalid('smtp_password','请填写邮箱授权码，或关闭邮件通知。');
      }
    } else {
      take('source');
      if (body.source === 'csv') {
        take('csv_path');
        body.csv_path = body.csv_path.replace(/^"(.*)"$/,'$1');
        if (!body.csv_path) invalid('csv_path','请点击「浏览文件」选择一份 CSV 成绩单。');
      }
      if (body.source === 'http') {
        take('route','grade_url','proxy','clear_password');
        if (body.route === 'session') take('session_cookie','clear_session_cookie');
        else {
          take('login_url','username','password');
          if (body.route === 'campus') {
            const origin = schoolOrigin(f.school.value);
            if (!origin) invalid('school','请粘贴以 https:// 开头的教务系统网址。');
            body.route = 'direct';
            body.login_url = origin+loginPath;
            body.grade_url = origin+gradePath;
          }
          if (body.route === 'cas') take('cas_url');
          else body.cas_url = '';
        }
        if (!capabilities.enhanced_http && body.proxy && !/^http:\/\//i.test(body.proxy)) invalid('proxy','当前版本支持 HTTP 代理，也可以留空直连。');
      }
    }
    return body;
  }
  function previewGrades(result, body) {
    preview = true;
    feedback();
    $('fields').hidden = true;
    $('preview').hidden = $('once').hidden = false;
    $('verified').textContent = `已读到 ${result.count} 门${body.source === 'demo' ? '模拟' : ''}课程`;
    $('examples').replaceChildren(...result.grades.map(g => {
      const row = document.createElement('div'), score = document.createElement('strong');
      score.textContent = g.score;
      row.append(g.name,score);
      return row;
    }));
    const seconds = cfg.interval_seconds;
    $('summary').textContent = `每 ${seconds % 60 ? seconds+' 秒' : seconds/60+' 分钟'}检查，连续 ${cfg.confirm_rounds} 次相同才确认变化。` + (body.source !== 'demo' && cfg.mail_enabled ? '邮件通知已开启。' : '不发邮件。');
    $('submit').textContent = '保存并开启监控';
    $('editTitle').focus();
  }
  async function save(body,action) {
    const replaced = status.baseline_ready && group === 'source' && (body.source !== cfg.source ||
      (body.source === 'csv' && body.csv_path !== cfg.csv_path) || (body.source === 'http' &&
        (body.session_cookie || body.clear_session_cookie || ['route','grade_url','username','login_url','cas_url'].some(k => k in body && body[k] !== cfg[k]))));
    const mailChange = status.notification.pending && group === 'mail' && (!body.mail_enabled || ['smtp_host','smtp_port','smtp_username','mail_to'].some(k => body[k] !== cfg[k]));
    if ((replaced || mailChange) && !confirm(replaced ? '切换来源会清空当前成绩、变化和待发通知。需要备份请先返回导出。继续？' : '此操作会清除待发通知。继续？')) return;
    await task('正在保存…',async () => {
      await api('settings',body);
      dirty = false;
      form.reset();
      cfg = null;
      feedback();
      await finish(action);
    });
  }
  form.onsubmit = e => {
    e.preventDefault();
    if (!cfg || $('fields').disabled) return;
    try {
      const body = values();
      if (group !== 'source' || preview) return save(body,preview ? 'start' : null);
      task('正在试读成绩，不会保存设置…',async () => previewGrades(await api('probe',body),body));
    } catch (err) { error(err); }
  };
  $('once').onclick = () => save(values(),'check');
  $('draft').onclick = () => {
    const body = {settings_revision:cfg.settings_revision,clear_password:f.clear_password.checked,clear_session_cookie:f.clear_session_cookie.checked};
    if (confirm('将只清除勾选的本机凭据，其他修改不会保存。继续？')) save(body,null);
  };
  $('testMail').onclick = () => task('正在发送测试邮件…',async () => {
    await api('test-mail',values());
    feedback('邮件服务器已接收测试邮件。请查看收件箱，确认后保存设置。');
  });
  $('erase').onclick = () => {
    if (!confirm('将清空本机保存的账号、凭据、成绩、变化和待发邮件。原始 CSV 与导出文件不受影响。继续？')) return;
    task('正在清空…',async () => {
      await api('reset',{});
      dirty = false;
      form.reset();
      cfg = null;
      feedback();
      await finish(null);
    });
  };
  $('pick').onclick = () => task('请在本机窗口选择 CSV 文件。',async () => {
    const {path} = await api('pick-csv',{});
    if (path) { f.csv_path.value = path; dirty = true; }
    feedback();
  });
  $('sample').onclick = () => {
    const a = document.createElement('a');
    a.download = '成绩模板.csv';
    a.href = URL.createObjectURL(new Blob(['\uFEFF学期,课程编号,课程名称,成绩,学分\r\n示例学期,DEMO-01,示例课程,85,2\r\n'],{type:'text/csv'}));
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href),1000);
  };
  form.oninput = e => {
    if (!cfg) return;
    dirty = true;
    feedback();
    if (e.target === f.route) {
      f.login_url.value = cfg.route === f.route.value ? cfg.login_url : '';
      f.password.value = f.session_cookie.value = '';
    }
    if (e.target === f.source) f.password.value = f.session_cookie.value = '';
    sync();
  };
  $('revise').onclick = () => section(group);
  $('back').onclick = () => preview ? section(group) : home();
  for (const b of $('groups').children) b.onclick = () => {
    if (cfg && b.dataset.group !== group && discard()) { populate(); section(b.dataset.group); }
  };
  window.addEventListener('beforeunload',e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
  return {open,lock,leave,error};
}
