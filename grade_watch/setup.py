"""Read-only source previews and local setup helpers for the dashboard."""
import smtplib
import ssl
import threading
from email.message import EmailMessage
from pathlib import Path

from .config import DEFAULTS, SECRET_KEYS, credential_scope, validate
from .engine import normalize
from .sources import configured, failure_message


class FormError(Exception):
    def __init__(self, field, message, status=400):
        super().__init__(message)
        self.field = field
        self.status = status


_HINTS = {
    'source': '请选择本地 CSV、演示数据或教务系统',
    'route': '请选择直接登录、CAS 或授权会话',
    'interval_seconds': '检查间隔应为 60 至 86400 之间的整数秒',
    'confirm_rounds': '确认次数应为 1 至 10 之间的整数',
    'smtp_port': '邮件端口应为 1 至 65535 之间的整数',
    'proxy': '请输入包含协议和端口的代理地址，不要包含账号或密码',
    'mail_enabled': '请重新选择是否启用邮件通知',
    'auto_start': '请重新选择是否启动时自动监控',
}


def _diagnose(settings, incoming):
    # Reuse the actual validators to locate invalid fields, never echo exceptions
    # or arbitrary client-supplied key names. Only called on rejected forms.
    values = settings.values.copy()
    for key in (*SECRET_KEYS, 'session_cookie'):
        if type(incoming.get('clear_' + key, False)) is not bool:
            return FormError('clear_' + key, '请重新选择是否清除已保存的凭据')
    for key, value in incoming.items():
        if key not in DEFAULTS:
            if key in ('clear_password', 'clear_smtp_password', 'has_password', 'has_smtp_password',
                       'session_cookie', 'clear_session_cookie', 'has_session_cookie',
                       'password_from_env', 'smtp_password_from_env'):
                continue
            return FormError('source', '设置包含不支持的字段，请刷新页面后重试')
        try:
            # Enabling notifications requires several other fields, checked below.
            values[key] = True if key == 'mail_enabled' and value is True else validate({key: value})[key]
        except ValueError:
            hint = '请填写有效的 HTTPS 地址，不要包含账号、密码或片段' if key.endswith('_url') else '请输入不超过 4096 字符的单行文本'
            return FormError(key, _HINTS.get(key, hint))
    if values['mail_enabled']:
        for key, label in (('smtp_host', 'SMTP 主机'), ('smtp_username', '发件账号'), ('mail_to', '收件邮箱')):
            if not values[key]:
                return FormError(key, '请填写' + label)
        try:
            validate(values)
        except ValueError:
            return FormError('mail_to', '请填写一个有效的收件邮箱，不支持多个地址')
    effective = settings.effective()
    for key in SECRET_KEYS:
        if ((settings.values[key] or effective[key]) and not incoming.get(key) and not incoming.get('clear_' + key)
                and credential_scope(values, key) != credential_scope(settings.values, key)):
            label = '邮件授权码' if key == 'smtp_password' else '登录密码'
            return FormError(key, f'账号或认证范围已改变，请重新填写{label}或明确清除旧凭据')
    if incoming.get('session_cookie') and (values['source'] != 'http' or values['route'] != 'session'):
        return FormError('route', '填写会话前，请选择教务系统的授权会话登录方式')
    if values['route'] == 'session' and not values['grade_url']:
        return FormError('grade_url', '请先填写会话对应的 HTTPS 成绩页地址')
    if 'session_cookie' in incoming and incoming['session_cookie'] != '':
        return FormError('session_cookie', '请填写不超过 16384 字符的有效单行 Cookie')
    if values['route'] == 'session' and effective['_session_cookie']:
        return FormError('grade_url', '成绩页与会话来源不一致，请重新填写会话或明确清除')
    return FormError('source', '设置无效，请检查来源和登录配置')


def preview(settings, incoming):
    for key, value in incoming.items():
        if key in DEFAULTS and isinstance(value, str):
            try:
                value.encode('utf-8')
            except UnicodeError:
                raise FormError(key, '文本含无效字符，请重新输入') from None
    try:
        return settings.preview(incoming)
    except ValueError:
        raise _diagnose(settings, incoming) from None


def _cookie_ready(cfg):
    from .adapters.jw_client import _bound_cookie, _origin
    try:
        _bound_cookie(cfg, _origin(cfg['_session_origin']))
    except ValueError:
        return False
    return True


def capabilities(cfg):
    try:
        from curl_cffi import CurlOpt
        from curl_cffi.requests import Session
    except Exception:
        enhanced = False
    else:
        enhanced = bool(CurlOpt and Session)
    return {'http_ready': True, 'enhanced_http': enhanced, 'cookie_ready': _cookie_ready(cfg)}


def _missing(cfg):
    if cfg['source'] == 'csv':
        return FormError('csv_path', '请选择扩展名为 .csv 的成绩文件')
    if not cfg['grade_url']:
        return FormError('grade_url', '请填写教务系统总成绩页的 HTTPS 地址')
    if cfg['route'] == 'session':
        if not _cookie_ready(cfg):
            return FormError('session_cookie', '请填写成绩页对应的有效会话 Cookie')
        return FormError('grade_url', '成绩页必须与授权会话的 HTTPS 来源一致')
    endpoint = 'cas_url' if cfg['route'] == 'cas' else 'login_url'
    if not cfg[endpoint]:
        return FormError(endpoint, '请填写所选登录方式的 HTTPS 登录地址')
    for key, label in (('username', '账号'), ('password', '密码')):
        if not cfg[key].strip():
            return FormError(key, '请填写教务系统登录' + label)
    return FormError(endpoint, '请检查 CAS 登录地址，服务回调须与成绩页同源')


def probe(engine, cfg):
    """The caller reserves engine.busy under its lock before releasing it for I/O."""
    if not configured(cfg):
        raise _missing(cfg)
    try:
        rows = normalize(engine.fetch({**cfg, 'mail_enabled': False, 'smtp_password': ''}))
    except Exception as exc:
        message = failure_message(exc, cfg['source'])
        field = {'csv': 'csv_path', 'http': 'grade_url', 'demo': 'source'}[cfg['source']]
        if cfg['source'] == 'http':
            if '缺少' in message:
                field = 'source'
            elif '登录' in message and '成绩页地址' not in message:
                field = {'cas': 'cas_url', 'session': 'session_cookie', 'direct': 'login_url'}[cfg['route']]
            elif cfg['proxy'] and '代理' in message:
                field = 'proxy'
        raise FormError(field, message) from None
    return {'count': len(rows), 'grades': rows[:3]}


def send_test_mail(cfg):
    """Explicit SMTP test only. Never read grades, run a check or touch the outbox."""
    if cfg['source'] == 'demo':
        raise FormError('source', '演示模式不发送邮件，请先选择真实成绩来源')
    if not cfg['mail_enabled']:
        raise FormError('mail_enabled', '请先开启邮件通知并填写邮件配置')
    if not cfg['smtp_password']:
        raise FormError('smtp_password', '请填写邮件授权码')
    try:
        msg = EmailMessage()
        msg['Subject'] = '个人成绩监控 · 邮件测试'
        msg['From'], msg['To'] = cfg['smtp_username'], cfg['mail_to']
        msg.set_content('这是一封测试邮件，用于确认邮件通知配置可用。')
        context = ssl.create_default_context()
        host, port = cfg['smtp_host'], cfg['smtp_port']
        conn = (smtplib.SMTP_SSL(host, port, timeout=20, context=context) if port == 465
                else smtplib.SMTP(host, port, timeout=20))
        with conn:
            if port != 465:
                conn.ehlo()
                conn.starttls(context=context)
                conn.ehlo()
            conn.login(cfg['smtp_username'], cfg['smtp_password'])
            conn.send_message(msg, to_addrs=[cfg['mail_to']])
    except smtplib.SMTPAuthenticationError:
        raise FormError('smtp_password', '邮件登录失败，请核对发件账号和授权码') from None
    except smtplib.SMTPRecipientsRefused:
        raise FormError('mail_to', '邮件服务器拒绝了收件地址，请检查邮箱') from None
    except smtplib.SMTPSenderRefused:
        raise FormError('smtp_username', '邮件服务器拒绝了发件地址，请检查发件账号') from None
    except Exception:
        raise FormError('smtp_host', '发送测试邮件失败，请检查 SMTP 主机、端口及加密连接') from None
    return {'sent': True}


_picker = threading.Lock()


def _dialog():
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    try:
        root.withdraw()
        return filedialog.askopenfilename(parent=root, title='选择成绩 CSV 文件', filetypes=[('CSV', '*.csv')])
    finally:
        root.destroy()


def pick_csv():
    if not _picker.acquire(blocking=False):
        raise FormError('csv_path', '已有文件选择窗口打开，请先完成选择', 409)
    try:
        try:
            path = _dialog() or ''
        except Exception:
            raise FormError('csv_path', '无法打开本机文件选择窗口，请手动填写 CSV 文件路径', 503) from None
        if path and Path(path).suffix.lower() != '.csv':
            raise FormError('csv_path', '请选择扩展名为 .csv 的文件')
        return {'path': path}
    finally:
        _picker.release()
