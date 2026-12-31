"""Exercise the real handler in memory, without opening a socket or GUI."""
import io
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

from grade_watch.engine import Engine
from grade_watch.server import main, make_handler
from tests.test_engine import MAIL, MAIL_SECRET, OfflineCase, SCHOOL_SECRET, row


class SetupTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, GRADE_WATCH_COOKIE='', GRADE_WATCH_COOKIE_ORIGIN=''))
        self.notifier = Mock()
        self.addCleanup(self.notifier.assert_not_called)
        self.dialog = self.enterContext(patch('grade_watch.setup._dialog', return_value=''))
        self.create_engine()

    def create_engine(self):
        self.engine = Engine(self.root, notifier=self.notifier)
        self.handler = make_handler(self.engine, self.root)
        self.server = SimpleNamespace(server_port=8770, closing=threading.Event())

    def request(self, path, payload=None, origin='http://127.0.0.1:8770'):
        body = b'' if payload is None else json.dumps(payload).encode()
        method = 'GET' if payload is None else 'POST'
        headers = f'{method} {path} HTTP/1.0\r\nHost: 127.0.0.1:8770\r\nX-Grade-Watch: 1\r\n'
        if origin:
            headers += f'Origin: {origin}\r\n'
        headers += f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'
        output = bytearray()
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(headers.encode() + body)
        sock.sendall.side_effect = output.extend
        self.handler(sock, ('127.0.0.1', 1234), self.server)
        head, content = bytes(output).split(b'\r\n\r\n', 1)
        for secret in (SCHOOL_SECRET.strip(), MAIL_SECRET, 'private-cookie'):
            self.assertNotIn(secret.encode(), content)
        return int(head.split()[1]), head, content

    def api(self, name, payload=None, status=200, **kwargs):
        actual, _, body = self.request('/api/' + name, payload, **kwargs)
        self.assertEqual(actual, status, body)
        response = json.loads(body)
        self.assertEqual(response['ok'], status == 200)
        if status == 200:
            return response['data']
        self.assertTrue(response['error'])
        return response.get('field')

    def test_demo_and_csv_do_not_write_or_change_status(self):
        initial = self.api('settings')
        status = self.api('status')
        data = self.api('probe', dict(source='demo', settings_revision=initial['settings_revision']))
        self.assertGreater(data['count'], 0)
        self.assertEqual(len(data['grades']), min(3, data['count']))
        (self.root / 'a.csv').write_text('课程名称,成绩\nA,85\nB,82\nC,90\nD,99\n', encoding='utf-8')
        data = self.api('probe', {'csv_path': 'a.csv'})
        self.assertEqual(data['count'], 4)
        self.assertEqual([r['name'] for r in data['grades']], list('ABC'))
        self.assertEqual(self.api('probe', {'csv_path': 'missing.csv'}, 400), 'csv_path')
        self.assertEqual(self.api('settings'), initial)
        self.assertEqual(self.api('status'), status)
        self.assertFalse(self.engine.path.exists())
        self.assertFalse(self.engine.settings.path.exists())

    def test_secrets_scope_revision_and_no_notification(self):
        self.engine.fetcher = Mock(return_value=[row()])
        old = self.api('settings')['settings_revision']
        current = self.api('settings', dict(MAIL, source='http', username='student', password=SCHOOL_SECRET,
                                           login_url='https://a.invalid/login', grade_url='https://a.invalid/g'))
        for name in ('probe', 'settings'):
            self.assertEqual(self.api(name, {'settings_revision': old}, 409), 'settings_revision')
            self.assertEqual(self.api(name, {'login_url': 'https://other.invalid'}, 400), 'password')
            self.assertEqual(self.api(name, {'smtp_host': 'other.invalid'}, 400), 'smtp_password')
        self.assertEqual(self.api('probe', {'clear_password': True}, 400), 'password')
        self.engine.fetcher.assert_not_called()
        with patch('grade_watch.config.atomic_json') as write, patch.object(self.engine, 'save') as save:
            self.assertEqual(self.api('probe', {'password': ''})['grades'], [row()])
            write.assert_not_called()
            save.assert_not_called()
        cfg = self.engine.fetcher.call_args.args[0]
        self.assertEqual(cfg['password'], SCHOOL_SECRET)
        self.assertFalse(cfg['mail_enabled'])
        self.assertEqual(self.api('settings'), current)
        self.engine.fetcher.side_effect = RuntimeError(SCHOOL_SECRET)
        self.assertEqual(self.api('probe', {}, 400), 'grade_url')
        self.assertFalse(self.engine.busy)

    def test_settings_and_probe_diagnostics(self):
        for name in ('settings', 'probe'):
            for key, value in [('grade_url', 'http://bad.invalid'), ('cas_url', 'https://[bad'),
                               ('smtp_port', 0), ('interval_seconds', 59), ('confirm_rounds', False),
                               ('proxy', 'bad'), ('username', ['invalid']), ('password', '\ud800')]:
                with self.subTest(name=name, key=key):
                    self.assertEqual(self.api(name, {key: value}, 400), key)
            self.assertEqual(self.api(name, dict(MAIL, mail_to='invalid'), 400), 'mail_to')
            self.assertEqual(self.api(name, {'mail_enabled': True}, 400), 'smtp_host')
        with patch.object(self.engine, 'update_settings', side_effect=RuntimeError(MAIL_SECRET)):
            self.api('settings', {}, 409)

    def test_exclusion_both_directions(self):
        self.api('settings', {'source': 'demo'})
        self.engine.running = True
        self.api('probe', {}, 409)
        self.engine.running = False
        self.engine.busy = True
        self.api('probe', {}, 409)
        self.assertTrue(self.engine.busy)
        self.engine.busy = False
        def fetch(cfg):
            for name in ('start', 'check', 'probe', 'settings', 'test-mail'):
                self.api(name, {}, 409)
            return [row()]
        self.engine.fetcher = fetch
        self.api('probe', {})
        self.assertFalse(self.engine.busy)

    def test_session_environment_and_dependency_flags(self):
        with patch.dict('sys.modules', {'curl_cffi': None}):
            self.assertEqual(self.api('capabilities'), {'http_ready': True, 'enhanced_http': False, 'cookie_ready': False})
        os.environ.update(GRADE_WATCH_COOKIE='private-cookie', GRADE_WATCH_COOKIE_ORIGIN='https://a.invalid')
        self.create_engine()
        self.assertTrue(self.api('capabilities')['cookie_ready'])
        self.engine.fetcher = Mock(return_value=[row()])
        cfg = dict(source='http', route='session', grade_url='https://other.invalid')
        self.assertEqual(self.api('probe', cfg, 400), 'grade_url')
        self.engine.fetcher.assert_not_called()
        self.api('probe', dict(cfg, grade_url='https://a.invalid/g'))
        self.assertEqual(self.engine.fetcher.call_args.args[0]['_session_cookie'], 'private-cookie')

    def test_session_form_preview_is_ephemeral_and_bound_to_origin(self):
        self.engine.fetcher = Mock(return_value=[row()])
        cfg = dict(source='http', route='session', grade_url='https://a.invalid/g')
        self.assertEqual(self.api('probe', cfg, 400), 'session_cookie')
        self.assertEqual(self.api('probe', dict(cfg, session_cookie='a\nb'), 400), 'session_cookie')
        self.api('probe', dict(cfg, session_cookie='private-cookie'))
        self.assertFalse(self.api('settings')['has_session_cookie'])
        self.assertTrue(self.api('settings', dict(cfg, session_cookie='private-cookie'))['has_session_cookie'])
        self.assertEqual(self.api('probe', {'grade_url': 'https://b.invalid/g'}, 400), 'grade_url')
        self.assertFalse(self.api('settings', {'clear_session_cookie': True})['has_session_cookie'])

    def test_explicit_mail_only_sends_a_fixed_message_without_saving(self):
        self.engine.fetcher = Mock()
        self.engine.state['grades'] = [row('private-course')]
        self.assertEqual(self.api('test-mail', dict(MAIL, source='demo'), 400), 'source')
        self.assertEqual(self.api('test-mail', {}, 400), 'mail_enabled')
        self.assertEqual(self.api('test-mail', dict(MAIL, smtp_password=''), 400), 'smtp_password')
        with patch('grade_watch.setup.smtplib.SMTP_SSL') as smtp, patch('grade_watch.setup.ssl.create_default_context'):
            conn = smtp.return_value
            self.assertEqual(self.api('test-mail', MAIL), {'sent': True})
            conn.login.assert_called_once_with(MAIL['smtp_username'], MAIL_SECRET)
            conn.send_message.assert_called_once()
            message = conn.send_message.call_args.args[0]
            self.assertEqual(conn.send_message.call_args.kwargs['to_addrs'], [MAIL['mail_to']])
            self.assertNotIn('private-course', message.get_content())
            self.assertIn('测试', message.get_content())
            conn.login.side_effect = RuntimeError(MAIL_SECRET)
            self.assertEqual(self.api('test-mail', MAIL, 400), 'smtp_host')
        self.assertFalse(self.engine.busy)
        self.assertFalse(self.engine.path.exists())
        self.assertFalse(self.engine.settings.path.exists())
        self.engine.fetcher.assert_not_called()

    def test_csv_dialog_is_same_origin_single_instance_and_safe(self):
        for origin in ('http://example.invalid', None):
            self.api('pick-csv', {}, 403, origin=origin)
        self.api('pick-csv', {'path': 'anything'}, 400)
        self.dialog.assert_not_called()
        self.assertEqual(self.api('pick-csv', {}), {'path': ''})
        def choose():
            self.assertEqual(self.api('pick-csv', {}, 409), 'csv_path')
            return 'C:/test.csv'
        self.dialog.side_effect = choose
        self.assertEqual(self.api('pick-csv', {}), {'path': 'C:/test.csv'})
        self.dialog.side_effect = ImportError(SCHOOL_SECRET)
        self.assertEqual(self.api('pick-csv', {}, 503), 'csv_path')

    def test_startup_respects_saved_flag_and_configured_source(self):
        for target in ('InstallationLock', 'LocalServer', 'signal.signal'):
            self.enterContext(patch('grade_watch.server.' + target))
        self.enterContext(patch('builtins.print'))
        engine = self.enterContext(patch('grade_watch.server.Engine')).return_value
        for flag, ready, cli, expected in [(False, True, False, False), (True, False, False, False),
                                           (True, True, False, True), (False, True, True, True)]:
            engine.settings.values = {'auto_start': flag}
            engine.configured.return_value = ready
            engine.start.reset_mock()
            main(['--no-open'] + (['--start'] if cli else []))
            self.assertEqual(engine.start.called, expected)

    def test_static_allowlist(self):
        for name, mime in [('setup.js', b'text/javascript'), ('dashboard.js', b'text/javascript'),
                           ('icons.svg', b'image/svg+xml')]:
            (self.root / name).write_bytes(b'fixture')
            code, head, data = self.request('/' + name)
            self.assertEqual((code, data), (200, b'fixture'))
            self.assertIn(mime, head)
        (self.root / 'other.js').write_bytes(b'private')
        self.assertEqual(self.request('/other.js')[0], 404)
