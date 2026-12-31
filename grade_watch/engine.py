"""农大单人成绩监控：新快照确认、差异记录与独立邮件队列。"""
import csv
import hashlib
import html
import io
import json
import re
import smtplib
import ssl
import threading
import time
from copy import deepcopy
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from .cau import configured, failure_message
from .config import DEFAULTS, Settings, atomic_json

FIELDS = ('term', 'code', 'name', 'score', 'credits', 'usual', 'final', 'status')
FIELD_LABELS = {'term': '学期', 'code': '课程编号', 'name': '课程名称', 'score': '成绩',
                'credits': '学分', 'usual': '平时成绩', 'final': '期末成绩', 'status': '构成状态'}
HEADERS = {'term': '开课学期', 'code': '课程编号', 'name': '课程名称', 'score': '成绩',
           'credits': '学分', 'usual': '平时成绩', 'final': '期末成绩', 'status': '构成状态'}
ALIASES = {
    '学期': 'term', '学年学期': 'term', '开课学期': 'term',
    '课程编号': 'code', '课程代码': 'code', '课程号': 'code',
    '课程名称': 'name', '课程名': 'name',
    '成绩': 'score', '总成绩': 'score', '总评成绩': 'score', '总评': 'score',
    '学分': 'credits', '平时成绩': 'usual', '期末成绩': 'final', '构成状态': 'status',
}
ARTIFACT_LABELS = (('csv', '成绩数据 CSV'), ('percent', '百分制成绩单 PDF'),
                   ('grade', '等级制成绩单 PDF'), ('html', '成绩页面 HTML'))
ARTIFACT_FILES = {'csv': '成绩数据.csv', 'percent': '成绩单_百分制.pdf',
                  'grade': '成绩单_等级制.pdf', 'html': '成绩页面.html'}


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def key(row):
    return row['term'], row['code'], row['name']


def normalize(rows):
    result, seen = [], set()
    if not isinstance(rows, list) or not rows or len(rows) > 10000:
        raise ValueError('未取得有效成绩，请检查教务系统；原基线已保留')
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError('成绩行格式不正确')
        mapped = {ALIASES.get(str(k).strip(), str(k).strip()): v for k, v in raw.items()}
        row = {f: str(mapped.get(f, '') if mapped.get(f) is not None else '').strip() for f in FIELDS}
        if not row['name'] or not row['score'] or any(len(v) > 500 for v in row.values()):
            raise ValueError('成绩缺少课程名称或成绩，已保留原记录')
        if key(row) in seen:
            raise ValueError('成绩含重复课程，请检查教务系统')
        seen.add(key(row))
        result.append(row)
    return sorted(result, key=key)


def digest(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def export_csv(rows):
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow([HEADERS[f] for f in FIELDS])
    for row in rows:
        values = []
        for field in FIELDS:
            value = str(row.get(field, ''))
            # Spreadsheet formula injection protection for exported untrusted cells.
            if value.startswith(('=', '+', '-', '@', '\t', '\r')):
                value = "'" + value
            values.append(value)
        writer.writerow(values)
    return ('\ufeff' + stream.getvalue()).encode('utf-8')


def diff(old, new):
    a, b = {key(r): r for r in old}, {key(r): r for r in new}
    changes = []
    for ident in sorted(set(a) | set(b)):
        before, after = a.get(ident), b.get(ident)
        if before != after:
            row = after or before
            changes.append(dict(kind='added' if before is None else 'removed' if after is None else 'updated',
                                name=row['name'], term=row['term'], before=before, after=after))
    return changes


def term_sort_key(term):
    parts = re.findall(r'\d+', str(term or ''))
    numbers = tuple(int(p) for p in parts[:3])
    return numbers + (str(term or ''),)


def _change_text(change):
    before, after = change.get('before'), change.get('after')
    if change['kind'] == 'added':
        return f"新增课程 · 成绩 {after.get('score', '')}"
    if change['kind'] == 'removed':
        return f"课程已移出成绩表 · 原成绩 {before.get('score', '')}"
    parts = []
    for field in ('score', 'credits', 'usual', 'final', 'status'):
        left, right = before.get(field, ''), after.get(field, '')
        if left != right:
            parts.append(f"{FIELD_LABELS[field]}：{left or '—'} → {right or '—'}")
    return '；'.join(parts) or '课程信息有更新'


def build_mail_html(cfg, changes, grades=None):
    """兼容旧版邮件风格的内联样式 HTML。"""
    esc = lambda value: html.escape(str(value if value is not None else ''))
    grades = grades or []
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M')
    change_rows = ''.join(
        '<tr>'
        f'<td style="padding:8px 10px;border:1px solid #d6dee8">{esc(c["term"])}</td>'
        f'<td style="padding:8px 10px;border:1px solid #d6dee8">{esc(c["name"])}</td>'
        f'<td style="padding:8px 10px;border:1px solid #d6dee8">{esc(_change_text(c))}</td>'
        '</tr>' for c in changes)
    changes_table = (
        '<table style="width:100%;border-collapse:collapse;font-size:15px">'
        '<thead><tr style="background:#f0f4f8">'
        '<th style="padding:8px 10px;border:1px solid #d6dee8;text-align:left">学期</th>'
        '<th style="padding:8px 10px;border:1px solid #d6dee8;text-align:left">课程</th>'
        '<th style="padding:8px 10px;border:1px solid #d6dee8;text-align:left">变动</th>'
        f'</tr></thead><tbody>{change_rows}</tbody></table>')
    summary = (
        '<table style="border-collapse:collapse;font-size:15px">'
        f'<tr><td style="padding:6px 18px 6px 0;color:#5a6572">账号</td><td><b>{esc(cfg.get("username", ""))}</b></td></tr>'
        f'<tr><td style="padding:6px 18px 6px 0;color:#5a6572">本次变动</td><td><b>{len(changes)} 门</b></td></tr>'
        f'<tr><td style="padding:6px 18px 6px 0;color:#5a6572">成绩总览</td><td>{len(grades)} 门</td></tr>'
        f'<tr><td style="padding:6px 18px 6px 0;color:#5a6572">生成时间</td><td>{stamp}</td></tr>'
        '</table>')
    sections = [
        '<h2 style="font-size:18px;color:#1f4e79;margin:22px 0 10px">本次变动</h2>',
        changes_table if changes else '<p style="color:#5a6572">本次没有课程变动。</p>',
    ]
    if grades:
        ordered = sorted(grades, key=lambda r: (term_sort_key(r['term']), r['name']), reverse=True)
        body = ''.join(
            '<tr>'
            f'<td style="padding:7px 10px;border:1px solid #d6dee8">{esc(r["term"])}</td>'
            f'<td style="padding:7px 10px;border:1px solid #d6dee8">{esc(r["name"])}</td>'
            f'<td style="padding:7px 10px;border:1px solid #d6dee8;text-align:center">{esc(r["credits"])}</td>'
            f'<td style="padding:7px 10px;border:1px solid #d6dee8;text-align:center"><b>{esc(r["score"])}</b></td>'
            f'<td style="padding:7px 10px;border:1px solid #d6dee8;text-align:center">{esc(r["usual"])}</td>'
            f'<td style="padding:7px 10px;border:1px solid #d6dee8;text-align:center">{esc(r["final"])}</td>'
            '</tr>' for r in ordered)
        sections += [
            '<h2 style="font-size:18px;color:#1f4e79;margin:22px 0 10px">完整成绩</h2>',
            '<table style="width:100%;border-collapse:collapse;font-size:14px">'
            '<thead><tr style="background:#f0f4f8">'
            '<th style="padding:7px 10px;border:1px solid #d6dee8;text-align:left">学期</th>'
            '<th style="padding:7px 10px;border:1px solid #d6dee8;text-align:left">课程</th>'
            '<th style="padding:7px 10px;border:1px solid #d6dee8">学分</th>'
            '<th style="padding:7px 10px;border:1px solid #d6dee8">成绩</th>'
            '<th style="padding:7px 10px;border:1px solid #d6dee8">平时</th>'
            '<th style="padding:7px 10px;border:1px solid #d6dee8">期末</th>'
            f'</tr></thead><tbody>{body}</tbody></table>',
        ]
    return (
        '<!doctype html><html lang="zh-CN"><body style="margin:0;background:#eef2f6;'
        'font-family:\'Microsoft YaHei\',Arial,sans-serif;color:#1e2a36">'
        '<div style="max-width:860px;margin:0 auto;padding:24px 12px">'
        '<div style="background:#1f4e79;color:#fff;padding:20px 24px;border-radius:10px 10px 0 0">'
        '<div style="font-size:22px;font-weight:700">中国农业大学 · 成绩更新通知</div>'
        f'<div style="margin-top:6px;font-size:14px;opacity:.9">{esc(cfg.get("username", ""))} · {stamp}</div>'
        '</div><div style="background:#fff;padding:22px 24px;border-radius:0 0 10px 10px">'
        f'{summary}{"".join(sections)}'
        '<p style="margin-top:22px;font-size:13px;color:#8a95a1">本邮件由个人成绩监控平台自动生成，成绩以教务系统为准。</p>'
        '</div></div></body></html>')


def send_mail(cfg, changes, grades=None):
    if not cfg.get('mail_enabled'):
        return False
    if not cfg.get('smtp_password'):
        raise ValueError('邮件授权码未配置，通知保留待重试')
    grades = grades or []
    msg = EmailMessage()
    msg['Subject'] = f'中国农业大学成绩更新 · {len(changes)} 门课程'
    msg['From'], msg['To'] = cfg['smtp_username'], cfg['mail_to']
    plain = '\n'.join(
        f"{c['term']} {c['name']}：{_change_text(c)}" for c in changes) or '本次没有课程变动。'
    msg.set_content(plain + '\n\n请使用支持 HTML 的邮件客户端查看完整通知。')
    msg.add_alternative(build_mail_html(cfg, changes, grades), subtype='html')
    # SSL 465 or explicit STARTTLS; never transmit auth over plaintext SMTP.
    if cfg['smtp_port'] == 465:
        with smtplib.SMTP_SSL(cfg['smtp_host'], cfg['smtp_port'], timeout=20,
                              context=ssl.create_default_context()) as conn:
            conn.login(cfg['smtp_username'], cfg['smtp_password'])
            conn.send_message(msg)
    else:
        with smtplib.SMTP(cfg['smtp_host'], cfg['smtp_port'], timeout=20) as conn:
            conn.ehlo()
            conn.starttls(context=ssl.create_default_context())
            conn.ehlo()
            conn.login(cfg['smtp_username'], cfg['smtp_password'])
            conn.send_message(msg)
    return True


class Engine:
    def __init__(self, root, fetcher=None, notifier=None):
        self.root = Path(root)
        self.settings = Settings(root)
        self.path = self.root / 'data' / 'state.json'
        identity = self.identity(self.settings.effective())
        previous = json.loads(self.path.read_text('utf-8')) if self.path.exists() else {}
        if previous:
            self.validate_state(previous)
        self.state = previous if previous.get('identity') == identity else self.empty_state(identity)
        mail_identity = self.mail_identity(self.settings.effective())
        if self.state.get('mail_identity') != mail_identity:
            self.state['outbox'] = []
        self.state['mail_identity'] = mail_identity
        self._shutdown = False
        self._storage_failed = False
        # Unfinished observations never survive restart as consecutive checks.
        self._reset_pending()
        self.last_attempt = self.state.get('last_checked')
        self.running = self.busy = False
        self.next_check = None
        self.last_error = self.notification_error = ''
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.worker = None
        self.fetcher, self.notifier = fetcher, notifier or send_mail

    def configured(self):
        return configured(self.settings.effective())

    def _reset_pending(self):
        self.pending = None
        self.pending_count = 0
        self.pending_required = self.settings.values['confirm_rounds']

    def identity(self, cfg):
        # 基线只归属于一个农大账号与登录方式，避免换号后误报。
        return digest(['cau', {'username': cfg.get('username', ''), 'route': cfg.get('route', 'auto')}])

    @staticmethod
    def mail_identity(cfg):
        return digest({k: cfg[k] for k in ('mail_enabled', 'mail_to', 'smtp_host', 'smtp_port', 'smtp_username')})

    @staticmethod
    def validate_state(state):
        if not isinstance(state, dict) or not isinstance(state.get('identity'), str):
            raise ValueError('本机状态格式损坏')
        for name, limit in (('grades', 10000), ('changes', 500), ('outbox', 10000)):
            if not isinstance(state.get(name), list) or len(state[name]) > limit:
                raise ValueError('本机状态格式损坏')
        if state['grades'] and normalize(state['grades']) != state['grades']:
            raise ValueError('本机状态成绩格式损坏')

        def valid_change(change):
            return (isinstance(change, dict) and change.get('kind') in ('added', 'removed', 'updated')
                    and all(isinstance(change.get(k), str) for k in ('id', 'at', 'name', 'term'))
                    and all(change.get(k) is None or (isinstance(change[k], dict)
                             and all(isinstance(change[k].get(f), str) for f in FIELDS))
                            for k in ('before', 'after')))

        if not all(valid_change(c) for c in state['changes']):
            raise ValueError('本机状态变更格式损坏')
        for batch in state['outbox']:
            if (not isinstance(batch, dict) or not isinstance(batch.get('id'), str)
                    or not isinstance(batch.get('changes'), list) or not batch['changes']
                    or not all(valid_change(c) for c in batch['changes'])):
                raise ValueError('本机状态通知格式损坏')
            grades = batch.get('grades')
            if grades is not None and (not isinstance(grades, list) or len(grades) > 10000
                                       or (grades and normalize(grades) != grades)):
                raise ValueError('本机状态通知成绩格式损坏')
        if 'last_checked' in state and not isinstance(state['last_checked'], str):
            raise ValueError('本机状态时间格式损坏')

    @staticmethod
    def empty_state(identity):
        return {'identity': identity, 'grades': [], 'changes': [], 'outbox': []}

    def save(self):
        atomic_json(self.path, self.state)

    def artifacts(self):
        out = self.root / 'data' / 'output'
        result = []
        for artifact_key, label in ARTIFACT_LABELS:
            path = out / ARTIFACT_FILES[artifact_key]
            if path.is_file():
                stat = path.stat()
                result.append({'key': artifact_key, 'label': label, 'name': path.name,
                               'bytes': stat.st_size,
                               'updated_at': datetime.fromtimestamp(stat.st_mtime, timezone.utc)
                               .isoformat(timespec='seconds')})
        return result

    def update_settings(self, payload):
        with self.lock:
            if self.running or self.busy:
                raise RuntimeError('请先停止监控，等待检查结束后再修改配置')
            if self._shutdown or self._storage_failed:
                raise RuntimeError('服务正在关闭或存储恢复失败，请重启后检查数据目录')
            previous = self.settings.values.copy()
            previous_state = deepcopy(self.state)
            existed = self.settings.path.exists()
            errors = self.last_error, self.notification_error
            try:
                result = self.settings.update(payload)
                current = self.settings.effective()
                identity = self.identity(current)
                if identity != self.state['identity']:
                    self.state = self.empty_state(identity)
                    self.last_error = self.notification_error = ''
                mail_identity = self.mail_identity(current)
                if self.state.get('mail_identity') != mail_identity:
                    self.state['outbox'] = []
                    self.notification_error = ''
                self.state['mail_identity'] = mail_identity
                self.save()
            except Exception:
                self.settings.values = previous
                self.state = previous_state
                self.last_error, self.notification_error = errors
                try:
                    if existed:
                        self.settings._persist(previous, None)
                    else:
                        self.settings.path.unlink(missing_ok=True)
                except Exception:
                    self._storage_failed = True
                    self.stop_event.set()
                raise
            self._reset_pending()
            if identity != previous_state['identity']:
                self.last_attempt = None
            return result

    def reset(self):
        """Wipe this installation's settings, grades and archived files after an explicit request."""
        with self.lock:
            if self.running or self.busy:
                raise RuntimeError('请先停止监控，等待检查结束后再清空')
            previous_values = self.settings.values.copy()
            try:
                self.settings.values = dict(DEFAULTS)
                self.state = self.empty_state(self.identity(self.settings.effective()))
                self.settings.path.unlink(missing_ok=True)
                self.path.unlink(missing_ok=True)
                out = self.root / 'data' / 'output'
                if out.is_dir():
                    for child in out.iterdir():
                        if child.is_file() and child.name in ARTIFACT_FILES.values():
                            child.unlink()
            except OSError:
                self.settings.values = previous_values
                raise RuntimeError('无法清除本机数据，请检查数据目录权限')
            self.last_error = self.notification_error = ''
            self.last_attempt = None
            self._reset_pending()
            return self.settings.public()

    def status(self):
        with self.lock:
            cfg = self.settings.values
            return dict(
                running=self.running, busy=self.busy, configured=self.configured(),
                last_checked=self.state.get('last_checked'), last_attempt=self.last_attempt,
                next_check=self.next_check, last_error=self.last_error,
                baseline_ready=bool(self.state['grades']), grades=deepcopy(self.state['grades']),
                changes=deepcopy(self.state['changes'][:-101:-1]),
                interval_seconds=cfg['interval_seconds'], confirm_rounds=cfg['confirm_rounds'],
                pending_count=self.pending_count, pending_required=self.pending_required,
                artifacts=self.artifacts(),
                notification=dict(enabled=cfg['mail_enabled'], pending=len(self.state['outbox']),
                                  last_error=self.notification_error))

    def fetch(self, cfg, *, archive=False):
        if self.fetcher:
            return self.fetcher(cfg)
        if archive:
            cfg = {**cfg, '_output_dir': str(self.root / 'data' / 'output'),
                   '_previous_rows': deepcopy(self.state['grades'])}
        from .adapters import fetch
        return fetch(cfg)

    def observe(self, rows, cfg):
        rows = normalize(rows)
        old = self.state['grades']
        if not old or rows == old:
            self.state['grades'] = rows
            self._reset_pending()
            return
        fingerprint = digest(rows)
        self.pending_count = self.pending_count + 1 if self.pending == fingerprint else 1
        self.pending = fingerprint
        self.pending_required = max(cfg['confirm_rounds'], 3 if len(rows) < len(old) * .7 else 1)
        if self.pending_count < self.pending_required:
            return
        changes = diff(old, rows)
        stamp = now()
        for index, change in enumerate(changes):
            change.update(id=f'{time.time_ns()}-{index}', at=stamp)
        self.state['grades'] = rows
        self.state['changes'] = (self.state['changes'] + changes)[-500:]
        if cfg['mail_enabled']:
            self.state['outbox'].append({'id': stamp, 'changes': changes, 'grades': deepcopy(rows)})
        self._reset_pending()

    def flush_outbox(self, cfg):
        if not cfg['mail_enabled']:
            return
        with self.lock:
            batch = self.state['outbox'][0] if self.state['outbox'] else None
        if batch is None:
            return
        try:
            if not self.notifier(cfg, batch['changes'], batch.get('grades') or []):
                return
            with self.lock:
                self.state['outbox'].pop(0)
                try:
                    self.save()
                except OSError:
                    self.state['outbox'].insert(0, batch)
                    raise
                self.notification_error = ''
        except Exception:
            with self.lock:
                self.notification_error = '邮件投递未确认，成绩不受影响；下次检查重试'

    def reserve_check(self):
        if self._shutdown or self._storage_failed:
            raise RuntimeError('服务正在关闭或存储恢复失败')
        if threading.current_thread() is self.thread and self.stop_event.is_set():
            raise RuntimeError('监控已经停止')
        if self.busy:
            raise RuntimeError('正在检查，请稍候')
        if not self.configured():
            raise ValueError('请先在设置中填写教务账号和密码')
        self.busy = True
        self.last_attempt = now()
        return self.settings.effective()

    def check(self):
        with self.lock:
            cfg = self.reserve_check()
        self.run_check(cfg)
        return self.status()

    def _record_snapshot(self, rows, cfg):
        with self.lock:
            old_state = deepcopy(self.state)
            try:
                self.observe(rows, cfg)
                self.state['last_checked'] = now()
                self.save()
            except Exception:
                self.state = old_state
                raise
            self.last_error = ''

    def run_check(self, cfg):
        try:
            fetched = False
            try:
                rows = self.fetch(cfg, archive=True)
                fetched = True
                self._record_snapshot(rows, cfg)
            except Exception as exc:
                with self.lock:
                    self._reset_pending()
                    if fetched and isinstance(exc, OSError):
                        reason = '无法保存检查结果，请检查本机存储空间和数据目录权限'
                    else:
                        reason = failure_message(exc)
                    self.last_error = f'检查失败：{reason}；原成绩已保留'
            # A delivery retry is independent of this round's fetch outcome.
            self.flush_outbox(cfg)
        finally:
            with self.lock:
                self.busy = False

    def request_check(self):
        with self.lock:
            cfg = self.reserve_check()
            self.worker = threading.Thread(target=self.run_check, args=(cfg,), daemon=True,
                                           name='grade-check')
            try:
                self.worker.start()
            except RuntimeError:
                self.busy = False
                raise
            return self.status()

    def start(self):
        with self.lock:
            if self._shutdown or self._storage_failed:
                raise RuntimeError('服务正在关闭或存储恢复失败')
            if self.running:
                return self.status()
            if not self.configured():
                raise ValueError('请先在设置中填写教务账号和密码')
            if self.busy:
                raise RuntimeError('请等待当前检查结束')
            self.running = True
            self.stop_event.clear()
            self.thread = threading.Thread(target=self.loop, daemon=True, name='grade-monitor')
            self.thread.start()
        return self.status()

    def loop(self):
        try:
            while not self.stop_event.is_set():
                try:
                    self.check()
                except (RuntimeError, ValueError):
                    pass
                with self.lock:
                    if self.stop_event.is_set():
                        break
                    delay = self.settings.values['interval_seconds']
                    self.next_check = datetime.fromtimestamp(time.time() + delay, timezone.utc).isoformat(timespec='seconds')
                if self.stop_event.wait(delay):
                    break
        finally:
            with self.lock:
                self.running = False
                self.next_check = None

    def close(self):
        with self.lock:
            self._shutdown = True
            self.stop_event.set()
            threads = (self.thread, self.worker)
        for thread in threads:
            if thread and thread is not threading.current_thread():
                thread.join()
        with self.lock:
            self.running = False
            self.next_check = None

    def stop(self):
        # An in-flight network request is allowed to finish within its timeout.
        with self.lock:
            self.stop_event.set()
            self.next_check = None
            if self.thread is None or not self.thread.is_alive():
                self.running = False
        return self.status()
