"""设置表单校验、教务连通性测试与邮件测试。"""
import smtplib
import ssl
from email.message import EmailMessage

from .cau import configured, failure_message
from .config import DEFAULTS, SECRET_KEYS, credential_scope, validate
from .engine import normalize


class FormError(Exception):
    def __init__(self, field, message, status=400):
        super().__init__(message)
        self.field = field
        self.status = status


_HINTS = {
    'route': '请选择自动识别、教务直登或统一身份认证（CAS）',
    'interval_seconds': '检查间隔应为 60 至 86400 之间的整数秒',
    'confirm_rounds': '确认次数应为 1 至 10 之间的整数',
    'smtp_port': '邮件端口应为 1 至 65535 之间的整数',
    'proxy': '请输入包含协议和端口的代理地址，例如 socks5h://127.0.0.1:1080，不要包含账号或密码',
    'mail_enabled': '请重新选择是否启用邮件通知',
    'auto_start': '请重新选择是否启动时自动监控',
}


def _diagnose(settings, incoming):
    # Reuse the actual validators to locate invalid fields, never echo exceptions
    # or arbitrary client-supplied key names. Only called on rejected forms.
    values = settings.values.copy()
    for key in SECRET_KEYS:
        if type(incoming.get('clear_' + key, False)) is not bool:
            return FormError('clear_' + key, '请重新选择是否清除已保存的凭据')
    for key, value in incoming.items():
        if key not in DEFAULTS:
            if key in ('clear_password', 'clear_smtp_password', 'has_password', 'has_smtp_password',
                       'password_from_env', 'smtp_password_from_env'):
                continue
            return FormError('route', '设置包含不支持的字段，请刷新页面后重试')
        try:
            values[key] = True if key == 'mail_enabled' and value is True else validate({key: value})[key]
        except ValueError:
            return FormError(key, _HINTS.get(key, '请输入不超过 4096 字符的单行文本'))
    if bool(values['username']) != bool(values['password']):
        if not values['username']:
            return FormError('username', '请填写教务账号（学号）')
        return FormError('password', '请填写教务密码，或明确清除旧密码')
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
    return FormError('route', '设置无效，请检查教务账号和登录方式')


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


def _missing(cfg):
    if not cfg.get('username', '').strip():
        return FormError('username', '请填写教务账号（学号）')
    if not cfg.get('password'):
        return FormError('password', '请填写教务密码')
    return FormError('route', '请检查教务账号、密码和登录方式')


def probe(engine, cfg):
    """The caller reserves engine.busy under its lock before releasing it for I/O."""
    if not configured(cfg):
        raise _missing(cfg)
    try:
        rows = normalize(engine.fetch({**cfg, 'mail_enabled': False, 'smtp_password': ''}))
    except Exception as exc:
        message = failure_message(exc)
        if '代理' in message or '网络' in message:
            field = 'proxy' if cfg.get('proxy') else 'route'
        elif '账号' in message or '密码' in message or '认证' in message:
            field = 'password'
        else:
            field = 'route'
        raise FormError(field, message) from None
    return {'count': len(rows), 'grades': rows[:3]}


def send_test_mail(cfg):
    """Explicit SMTP test only. Never read grades, run a check or touch the outbox."""
    if not cfg['mail_enabled']:
        raise FormError('mail_enabled', '请先开启邮件通知并填写邮件配置')
    if not cfg['smtp_password']:
        raise FormError('smtp_password', '请填写邮件授权码')
    try:
        msg = EmailMessage()
        msg['Subject'] = '中国农业大学成绩监控 · 邮件测试'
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
