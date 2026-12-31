const routeText = {
  auto: '自动识别：优先教务系统直登，失败后尝试统一身份认证。',
  direct: '教务系统直登：直接使用学号与教务密码登录。',
  cas: '统一身份认证（CAS）：通过学校统一认证登录。'
};

export function createSetup($, api, show, home, finish) {
  const form = $('form'), f = form.elements;
  let cfg = null, status = null, offline = false, busy = false, dirty = false, preview = false, previewBody = null;

  function feedback(text = '', type = '') {
    $('feedback').textContent = text;
    $('feedback').className = type;
    $('feedback').hidden = !text;
    form.querySelectorAll('[aria-invalid]').forEach(el => el.removeAttribute('aria-invalid'));
  }

  function error(err) {
    feedback(err.message || '操作失败，请重试', 'error');
    const field = err.field === 'source' ? 'route' : err.field;
    const aliases = {interval_seconds: 'interval_minutes', settings_revision: 'submit', route: 'route'};
    const control = f.namedItem(aliases[field] || field);
    if (control?.closest('details')) control.closest('details').open = true;
    if (control && control.getClientRects().length && !preview) {
      control.setAttribute('aria-invalid', 'true');
      control.setAttribute('aria-describedby', 'feedback');
      control.focus();
    }
    $('feedback').scrollIntoView({block: 'nearest'});
  }

  function lock(data, disabled) {
    status = data;
    offline = disabled;
    const blocked = status.running || status.busy;
    $('lock').hidden = !blocked || busy;
    $('lock').firstElementChild.textContent = status.running ? '修改前请先暂停监控。' : '检查结束后即可修改。';
    $('pause').hidden = !status.running;
    $('fields').disabled = busy || blocked || offline;
    for (const id of ['submit', 'saveOnly', 'erase', 'testMail']) $(id).disabled = $('fields').disabled || !cfg || busy;
    $('back').disabled = busy;
  }

  async function task(message, job) {
    if (busy) return;
    busy = true;
    lock(status, offline);
    feedback(message);
    let failure;
    try { await job(); }
    catch (e) { failure = e; }
    finally {
      busy = false;
      lock(status, offline);
      if (cfg) sync();
      if (failure) error(failure);
    }
  }

  function sync() {
    const route = f.route.value;
    $('credentialHint').textContent = routeText[route] || '';
    $('smtp').hidden = !f.mail_enabled.checked;
    $('clearPasswordRow').hidden = !cfg?.has_password;
    const clearSmtp = f.clear_smtp_password.closest('label');
    clearSmtp.hidden = !cfg?.has_smtp_password;
    for (const k of ['password', 'smtp_password']) {
      const fromEnv = Boolean(cfg?.[k + '_from_env']);
      f[k].disabled = busy || offline || f['clear_' + k].checked || fromEnv || $('fields').disabled;
      f[k].placeholder = fromEnv ? '由启动环境提供' : cfg?.['has_' + k] ? '留空沿用已保存的密码' : '';
    }
    if (f.clear_password.checked) f.password.value = '';
    if (f.clear_smtp_password.checked) f.smtp_password.value = '';
    const hasSavedPassword = Boolean(cfg?.has_password) && !f.clear_password.checked && !f.password.value;
    $('submit').textContent = preview ? '保存并开启监控' : '验证并读取成绩';
    $('saveOnly').hidden = preview;
  }

  function populate() {
    form.reset();
    for (const el of form.querySelectorAll('[name]')) {
      if (el.type === 'checkbox') el.checked = Boolean(cfg[el.name]);
      else if (el.name in cfg) el.value = cfg[el.name] ?? '';
      else if (el.name === 'interval_minutes') el.value = Math.max(1, Math.round((cfg.interval_seconds || 900) / 60));
    }
    $('privacy').hidden = !cfg.username && !cfg.has_password && !cfg.mail_to && !status?.baseline_ready;
    $('privacy').open = false;
    $('form').querySelectorAll('details').forEach(d => { if (d.id !== 'privacy') d.open = false; });
    preview = false;
    previewBody = null;
    $('fields').hidden = false;
    $('preview').hidden = true;
    dirty = false;
    sync();
  }

  async function open() {
    cfg = null;
    show('editor');
    $('form').hidden = false;
    $('fields').hidden = true;
    $('preview').hidden = true;
    feedback('正在读取设置…');
    await task('正在读取设置…', async () => {
      cfg = await api('settings');
      populate();
      feedback();
    });
  }

  const discard = () => !dirty || confirm('放弃还没保存的修改？');

  function leave() {
    if (busy || !discard()) return false;
    form.reset();
    feedback();
    cfg = null;
    return true;
  }

  function invalid(field, message) {
    throw Object.assign(Error(message), {field});
  }

  function values() {
    const body = {settings_revision: cfg.settings_revision};
    function take(...names) {
      for (const name of names) {
        const el = f[name];
        body[name] = el.type === 'checkbox' ? el.checked
          : el.type === 'number' ? Number(el.value) : el.type === 'password' ? el.value : el.value.trim();
      }
    }
    take('username', 'password', 'route', 'proxy', 'confirm_rounds', 'auto_start',
      'mail_enabled', 'mail_to', 'smtp_username', 'smtp_password', 'smtp_host', 'smtp_port',
      'clear_password', 'clear_smtp_password');
    const minutes = Number(f.interval_minutes.value);
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) {
      invalid('interval_minutes', '检查间隔请填写 1 到 1440 之间的整数分钟。');
    }
    body.interval_seconds = minutes * 60;
    if (!Number.isInteger(body.confirm_rounds) || body.confirm_rounds < 1 || body.confirm_rounds > 10) {
      invalid('confirm_rounds', '确认次数应为 1 到 10 之间的整数。');
    }
    if (!body.username) invalid('username', '请填写教务账号（学号）。');
    if (!body.password && (!cfg.has_password || body.clear_password)) {
      invalid('password', '请填写教务密码。');
    }
    if (body.route !== cfg.route && !body.password) {
      invalid('password', '更改登录方式后请重新填写教务密码。');
    }
    if (body.mail_enabled) {
      if (!body.mail_to) invalid('mail_to', '请填写收件邮箱。');
      if (!body.smtp_host) invalid('smtp_host', '请填写 SMTP 服务器。');
      if (!body.smtp_username) invalid('smtp_username', '请填写发件账号。');
      if (!body.smtp_password && (!cfg.has_smtp_password || body.clear_smtp_password)) {
        invalid('smtp_password', '请填写邮箱授权码。');
      }
      if (!Number.isInteger(body.smtp_port) || body.smtp_port < 1 || body.smtp_port > 65535) {
        invalid('smtp_port', 'SMTP 端口应为 1 到 65535 之间的整数。');
      }
    }
    return body;
  }

  function showPreview(result, body) {
    preview = true;
    previewBody = body;
    feedback();
    $('fields').hidden = true;
    $('preview').hidden = false;
    $('verified').textContent = `验证成功，已读到 ${result.count} 门课程`;
    $('examples').replaceChildren(...result.grades.map(g => {
      const row = document.createElement('div');
      const score = document.createElement('strong');
      score.textContent = g.score;
      row.append(g.name, score);
      return row;
    }));
    const minutes = Math.round(cfg.interval_seconds / 60);
    $('summary').textContent = `每 ${minutes} 分钟检查一次，连续 ${cfg.confirm_rounds} 次结果一致才确认变化。` +
      (cfg.mail_enabled ? '成绩更新后会发送邮件提醒。' : '未开启邮件提醒。');
    sync();
    $('submit').focus();
  }

  function sectionBack() {
    preview = false;
    previewBody = null;
    $('fields').hidden = false;
    $('preview').hidden = true;
    feedback();
    sync();
  }

  async function save(body, action) {
    const accountChanged = status?.baseline_ready && (body.username !== cfg.username || body.route !== cfg.route);
    if (accountChanged && !confirm('更换教务账号或登录方式会清空当前已存成绩和变化记录。继续？')) return;
    const mailChanged = status?.notification?.pending && f.mail_enabled.checked && (
      body.mail_to !== cfg.mail_to || body.smtp_host !== cfg.smtp_host ||
      body.smtp_username !== cfg.smtp_username || body.smtp_port !== cfg.smtp_port);
    if (mailChanged && !confirm('更换邮件配置会清除待发送的通知。继续？')) return;
    await task('正在保存…', async () => {
      await api('settings', body);
      dirty = false;
      form.reset();
      cfg = null;
      feedback();
      await finish(action);
    });
  }

  form.onsubmit = e => {
    e.preventDefault();
    if (!cfg || $('fields').disabled && !preview) return;
    try {
      const body = preview ? previewBody : values();
      if (preview) return save(body, 'start');
      task('正在登录教务系统试读成绩，不会保存设置…', async () => {
        const result = await api('probe', body);
        showPreview(result, body);
      });
    } catch (err) { error(err); }
  };

  $('saveOnly').onclick = () => {
    if (!cfg || $('fields').disabled) return;
    try { save(values(), null); } catch (err) { error(err); }
  };

  $('testMail').onclick = () => {
    if (!cfg || $('fields').disabled) return;
    task('正在发送测试邮件…', async () => {
      await api('test-mail', values());
      feedback('测试邮件已发送，请到收件箱查收。确认无误后记得保存设置。');
    });
  };

  $('erase').onclick = () => {
    if (!confirm('将清空本机保存的账号、密码、成绩、变化记录和归档文件。继续？')) return;
    task('正在清空…', async () => {
      await api('reset', {});
      dirty = false;
      form.reset();
      cfg = null;
      feedback();
      await finish(null);
    });
  };

  form.oninput = e => {
    if (!cfg) return;
    dirty = true;
    feedback();
    if (e.target === f.route) {
      f.password.value = '';
      f.clear_password.checked = false;
    }
    sync();
  };

  $('revise').onclick = sectionBack;
  $('back').onclick = () => preview ? sectionBack() : home();
  window.addEventListener('beforeunload', e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });

  return {open, lock, leave, error};
}
