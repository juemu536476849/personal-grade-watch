"""本机单人配置；密钥只在写入磁盘时保存，接口永不回显。"""
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

DEFAULTS = dict(
    username='', password='', route='auto', proxy='',
    interval_seconds=900, confirm_rounds=2, auto_start=False,
    mail_enabled=False, smtp_host='', smtp_port=465, smtp_username='',
    smtp_password='', mail_to='',
)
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


def credential_scope(cfg, key):
    if key == 'smtp_password':
        return ('smtp', cfg['smtp_host'].lower(), cfg['smtp_port'], cfg['smtp_username'])
    return ('cau', cfg['username'], cfg['route'])


def validate(values):
    if not isinstance(values, dict):
        raise ValueError('配置必须是对象')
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
    if cfg['route'] not in ('auto', 'direct', 'cas'):
        raise ValueError('登录方式只能是自动、教务直登或统一身份认证')
    for key, low, high in [('interval_seconds', 60, 86400), ('confirm_rounds', 1, 10),
                           ('smtp_port', 1, 65535)]:
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError(f'{key} 需为 {low}–{high} 之间的整数')
    if type(cfg['auto_start']) is not bool or type(cfg['mail_enabled']) is not bool:
        raise ValueError('自动监控和邮件开关需为布尔值')
    if cfg['username'] and (len(cfg['username']) > 64 or any(ord(c) < 33 for c in cfg['username'])):
        raise ValueError('教务账号格式不正确')
    if cfg['proxy']:
        u = urlsplit(cfg['proxy'])
        if (u.scheme not in ('http', 'https', 'socks5', 'socks5h') or not u.hostname
                or u.username is not None or u.password is not None
                or '%' in u.netloc or u.path not in ('', '/') or '?' in cfg['proxy']
                or '#' in cfg['proxy']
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
        stored = json.loads(self.path.read_text('utf-8')) if self.path.exists() else {}
        if not isinstance(stored, dict):
            raise ValueError('本机配置格式损坏')
        # 旧版/早期试用版配置里可能有多账号、数据源等字段，忽略后按新结构读取。
        self.values = validate({k: v for k, v in stored.items() if k in DEFAULTS})
        self._environment = {key: os.environ.get('GRADE_WATCH_' + key.upper())
                             for key in SECRET_KEYS}
        self._expected = {key: os.environ.get('GRADE_WATCH_' + key.upper() + '_SCOPE', '')
                          for key in SECRET_KEYS}

    def _from_env(self, values, key):
        if self._environment[key] is None:
            return False
        scope = credential_scope(values, key)
        expected = self._expected[key].strip()
        if not expected:
            return True
        parts = {str(part).lower() for part in scope[1:]}
        expected = self._expected[key].strip().lower()
        return bool(expected) and set(expected.split()) <= parts

    def public(self):
        result = self.values.copy()
        effective = self.effective()
        for key in SECRET_KEYS:
            result['has_' + key] = bool(effective[key])
            result[key + '_from_env'] = self._from_env(self.values, key)
            result[key] = ''
        return result

    def _effective(self, values, cleared=()):
        result = values.copy()
        for key in SECRET_KEYS:
            if key not in cleared and self._from_env(result, key):
                result[key] = self._environment[key]
        return result

    def effective(self):
        return self._effective(self.values)

    def preview(self, incoming):
        """Resolve secrets for an internal probe only; never serialize this result."""
        values, cleared = self._candidate(incoming)
        return self._effective(values, cleared)

    def _candidate(self, incoming):
        if not isinstance(incoming, dict):
            raise ValueError('配置必须是对象')
        incoming = incoming.copy()
        for key in SECRET_KEYS:
            incoming.pop('has_' + key, None)
            incoming.pop(key + '_from_env', None)
        previous_effective = self.effective()
        cleared = set()
        for key in SECRET_KEYS:
            clear = incoming.pop('clear_' + key, False)
            if type(clear) is not bool:
                raise ValueError('清除密码开关需为布尔值')
            if clear:
                cleared.add(key)
                incoming[key] = ''
            elif incoming.get(key) == '':
                incoming.pop(key)
        values = validate({**self.values, **incoming})
        if bool(values['username']) != bool(values['password']):
            raise ValueError('教务账号和密码需要同时填写（修改账号后请重新输入密码）')
        for key in SECRET_KEYS:
            if credential_scope(values, key) != credential_scope(self.values, key):
                if (previous_effective[key] or key in cleared) and not incoming.get(key) and key not in cleared:
                    raise ValueError('凭据作用域已变化，请重新输入密码或明确清除旧密码')
        return values, cleared

    def _persist(self, values, _session):
        atomic_json(self.path, values)

    def update(self, incoming):
        values, session = self._candidate(incoming)
        self._effective(values, session)
        self._persist(values, session)
        self.values = values
        return self.public()
