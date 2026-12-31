"""Single local installation; secrets are never returned by the API."""
import json
import os
import tempfile
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

DEFAULTS = dict(source='csv', csv_path='', grade_url='', login_url='', cas_url='', route='direct',
                username='', password='', proxy='', interval_seconds=900, confirm_rounds=2, auto_start=False,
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
    if type(cfg['auto_start']) is not bool:
        raise ValueError('自动监控开关需为布尔值')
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


class _Session(NamedTuple):
    cookie: str = ''
    origin: str = ''
    ignore_env: bool = True


class Settings:
    def __init__(self, root):
        self.path = Path(root) / 'data' / 'config.json'
        stored = json.loads(self.path.read_text('utf-8')) if self.path.exists() else {}
        if not isinstance(stored, dict):
            raise ValueError('本机配置格式损坏')
        ignore_env = stored.pop('_ignore_env_session', False)
        if type(ignore_env) is not bool:
            raise ValueError('本机会话设置格式损坏')
        self.values = validate(stored)
        self._environment = {key: os.environ.get('GRADE_WATCH_' + key.upper()) for key in SECRET_KEYS}
        self._scopes = {key: credential_scope(self.values, key) for key in SECRET_KEYS}
        self._expected = {key: os.environ.get('GRADE_WATCH_' + key.upper() + '_ORIGIN', '') for key in SECRET_KEYS}
        if ignore_env:
            self._session = _Session()
            return
        origin = os.environ.get('GRADE_WATCH_COOKIE_ORIGIN', '')
        if origin:
            origin_parts = urlsplit(origin)
            if origin_parts.path not in ('', '/') or origin_parts.query or origin_parts.fragment:
                raise ValueError('会话来源必须为不含路径和查询的 HTTPS origin')
            origin = https_origin(origin)
        # One in-memory slot: replacing or clearing it cannot uncover an old cookie.
        self._session = _Session(os.environ.get('GRADE_WATCH_COOKIE', ''), origin, ignore_env=False)

    def _from_env(self, values, key):
        if self._environment[key] is None:
            return False
        scope = credential_scope(values, key)
        expected = self._expected[key]
        if not expected:
            return scope == self._scopes[key]
        if scope[1:] != self._scopes[key][1:]:
            return False
        if key == 'smtp_password':
            return expected.lower() == scope[0]
        return bool(scope[0]) and https_origin(expected) == scope[0]

    def public(self):
        result = self.values.copy()
        effective = self.effective()
        for key in SECRET_KEYS:
            result['has_' + key] = bool(effective[key])
            result[key + '_from_env'] = self._from_env(self.values, key)
            result[key] = ''
        result['has_session_cookie'] = bool(effective['_session_cookie'])
        return result

    def effective(self):
        return self._effective(self.values, self._session)

    def _effective(self, values, session):
        result = values.copy()
        for key in SECRET_KEYS:
            if self._from_env(values, key):
                result[key] = self._environment[key]
        result['_session_cookie'], result['_session_origin'] = session.cookie, session.origin
        return result

    def preview(self, incoming):
        """Resolve secrets for an internal probe only; never serialize this result."""
        return self._effective(*self._candidate(incoming))

    def _next_session(self, values, cookie, clear):
        if type(clear) is not bool or not isinstance(cookie, str):
            raise ValueError('会话设置格式不正确')
        if clear:
            return _Session()
        selected = values['source'] == 'http' and values['route'] == 'session'
        if cookie:
            if not selected or not values['grade_url']:
                raise ValueError('请先选择授权会话并填写成绩页地址')
            if not cookie.strip() or len(cookie) > 16384 or any(not 32 <= ord(c) <= 126 for c in cookie):
                raise ValueError('请填写有效的单行会话 Cookie')
            return _Session(cookie.strip(), https_origin(values['grade_url']))
        if not selected:
            if self.values['source'] == 'http' and self.values['route'] == 'session':
                return _Session()
        elif self._session.cookie and (not values['grade_url'] or https_origin(values['grade_url']) != self._session.origin):
            raise ValueError('会话来源不一致，请重新填写会话或明确清除')
        return self._session

    def _candidate(self, incoming):
        if not isinstance(incoming, dict):
            raise ValueError('配置必须是对象')
        incoming = incoming.copy()
        cookie = incoming.pop('session_cookie', '')
        clear_cookie = incoming.pop('clear_session_cookie', False)
        incoming.pop('has_session_cookie', None)
        previous_effective = self.effective()
        cleared = set()
        for key in SECRET_KEYS:
            clear = incoming.pop('clear_' + key, False)
            incoming.pop('has_' + key, None)
            incoming.pop(key + '_from_env', None)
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
                if (self.values[key] or previous_effective[key]) and not incoming.get(key) and key not in cleared:
                    raise ValueError('凭据作用域已变化，请重新输入密码或明确清除旧密码')
        return values, self._next_session(values, cookie, clear_cookie)

    def _persist(self, values, session):
        # Remember the opt-out across restarts, never the cookie or its binding.
        stored = values.copy()
        if session.ignore_env:
            stored['_ignore_env_session'] = True
        atomic_json(self.path, stored)

    def update(self, incoming):
        values, session = self._candidate(incoming)
        self._effective(values, session)  # Validate environment scopes before writing.
        self._persist(values, session)
        self.values, self._session = values, session
        return self.public()
