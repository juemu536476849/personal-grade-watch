"""Single local installation; secrets are never returned by the API."""
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

DEFAULTS = dict(source='csv', csv_path='', grade_url='', login_url='', cas_url='', route='direct',
                username='', password='', proxy='', interval_seconds=900, confirm_rounds=2,
                mail_enabled=False, smtp_host='', smtp_port=465, smtp_username='', smtp_password='', mail_to='')
SECRET_KEYS = ('password', 'smtp_password')


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(json.dumps(value, ensure_ascii=False, indent=2))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def https_origin(url):
    if not isinstance(url, str) or not url or any(ord(c) < 33 or ord(c) > 126 or c == '\\' for c in url):
        raise ValueError('地址必须是有效的 HTTPS URL')
    try:
        u = urlsplit(url)
        if u.scheme != 'https' or not u.hostname or u.username is not None or u.password is not None or '%' in u.netloc or '#' in url or u.port == 0:
            raise ValueError
        host = '[' + u.hostname + ']' if ':' in u.hostname else u.hostname
        return 'https://' + host + (':' + str(u.port) if u.port and u.port != 443 else '')
    except ValueError:
        raise ValueError('地址必须是有效的 HTTPS URL') from None


def credential_scope(cfg, key):
    if key == 'smtp_password':
        return (cfg['smtp_host'].lower(), cfg['smtp_port'], cfg['smtp_username'])
    endpoint = cfg['cas_url'] if cfg['route'] == 'cas' else cfg['login_url']
    return (https_origin(endpoint) if endpoint else '', cfg['username'], cfg['route'])


def validate(values):
    if set(values) - set(DEFAULTS):
        raise ValueError('不支持的配置字段')
    cfg = {**DEFAULTS, **values}
    for key, default in DEFAULTS.items():
        if isinstance(default, str) and not isinstance(cfg[key], str):
            raise ValueError('文本配置格式不正确')
        if isinstance(cfg[key], str):
            if len(cfg[key]) > 4096 or '\x00' in cfg[key] or '\r' in cfg[key] or '\n' in cfg[key]:
                raise ValueError('配置文本过长或含非法字符')
            if key not in SECRET_KEYS:
                cfg[key] = cfg[key].strip()
    if cfg['source'] not in ('csv', 'http', 'demo') or cfg['route'] not in ('direct', 'cas', 'session'):
        raise ValueError('请选择支持的成绩来源和登录方式')
    for key, low, high in [('interval_seconds', 60, 86400), ('confirm_rounds', 1, 10), ('smtp_port', 1, 65535)]:
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError(f'{key} 需为 {low}–{high} 之间的整数')
    if type(cfg['mail_enabled']) is not bool:
        raise ValueError('邮件开关需为布尔值')
    for key in ('grade_url', 'login_url', 'cas_url'):
        if cfg[key]:
            https_origin(cfg[key])
    if cfg['proxy']:
        u = urlsplit(cfg['proxy'])
        if (u.scheme not in ('http', 'https', 'socks5', 'socks5h') or not u.hostname or u.username is not None or u.password is not None
                or '%' in u.netloc or u.path not in ('', '/') or '?' in cfg['proxy'] or '#' in cfg['proxy']
                or any(ord(c) < 33 or ord(c) > 126 or ord(c) == 92 for c in cfg['proxy'])):
            raise ValueError('代理地址格式不正确，不支持在地址中填写密码')
        try:
            if not u.port:
                raise ValueError('代理需包含端口')
        except ValueError as exc:
            raise ValueError('代理需包含有效端口') from exc
    if cfg['mail_enabled']:
        if not cfg['smtp_host'] or not cfg['smtp_username'] or not cfg['mail_to']:
            raise ValueError('请填写 SMTP 主机、账号和唯一收件地址')
        if '@' not in cfg['mail_to'] or any(x in cfg['mail_to'] for x in ',;<> '):
            raise ValueError('只允许填写一个收件邮箱')
    return cfg


class Settings:
    def __init__(self, root):
        self.path = Path(root) / 'data' / 'config.json'
        self.values = validate(json.loads(self.path.read_text('utf-8'))) if self.path.exists() else DEFAULTS.copy()
        self._environment = {key: os.environ.get('GRADE_WATCH_' + key.upper()) for key in SECRET_KEYS}
        self._scopes = {key: credential_scope(self.values, key) for key in SECRET_KEYS}
        self._expected = {key: os.environ.get('GRADE_WATCH_' + key.upper() + '_ORIGIN', '') for key in SECRET_KEYS}
        self._cookie = os.environ.get('GRADE_WATCH_COOKIE', '')
        self._cookie_origin = os.environ.get('GRADE_WATCH_COOKIE_ORIGIN', '')
        if self._cookie_origin:
            origin_parts = urlsplit(self._cookie_origin)
            if origin_parts.path not in ('', '/') or origin_parts.query or origin_parts.fragment:
                raise ValueError('会话来源必须为不含路径和查询的 HTTPS origin')
            self._cookie_origin = https_origin(self._cookie_origin)

    def public(self):
        result = self.values.copy()
        effective = self.effective()
        for key in SECRET_KEYS:
            result['has_' + key] = bool(effective[key])
            result[key] = ''
        return result

    def effective(self):
        result = self.values.copy()
        for key in SECRET_KEYS:
            env = self._environment[key]
            scope = credential_scope(result, key)
            permitted = scope == self._scopes[key]
            expected = self._expected[key]
            if expected:
                permitted = (expected.lower() == result['smtp_host'].lower() and scope[1:] == self._scopes[key][1:] if key == 'smtp_password'
                             else bool(scope[0]) and https_origin(expected) == scope[0] and scope[1:] == self._scopes[key][1:])
            if env is not None and permitted:
                result[key] = env
        result['_session_cookie'] = self._cookie
        result['_session_origin'] = self._cookie_origin
        return result

    def update(self, incoming):
        incoming = incoming.copy()
        previous_effective = self.effective()
        cleared = set()
        for key in SECRET_KEYS:
            clear = incoming.pop('clear_' + key, False)
            incoming.pop('has_' + key, None)
            if type(clear) is not bool:
                raise ValueError('清除密码开关需为布尔值')
            if clear:
                cleared.add(key)
                incoming[key] = ''
            elif incoming.get(key) == '':
                incoming.pop(key)
        values = validate({**self.values, **incoming})
        for key in SECRET_KEYS:
            if credential_scope(values, key) != credential_scope(self.values, key):
                if previous_effective[key] and not incoming.get(key) and key not in cleared:
                    raise ValueError('凭据作用域已变化，请重新输入密码或明确清除旧密码')
        atomic_json(self.path, values)
        self.values = values
        return self.public()
