import http.client
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from grade_watch.engine import Engine
from grade_watch.server import LocalServer, make_handler
from tests._support import ROOT, remove_root, temp_root

CAU = {'username': '20240001', 'password': 'secret', 'route': 'auto'}
MAIL = {'mail_enabled': True, 'smtp_host': 'smtp.example.invalid', 'smtp_port': 465,
        'smtp_username': 'from@example.invalid', 'smtp_password': 'mail-secret',
        'mail_to': 'me@example.invalid'}
ROWS = [{'term': '2024-2025学年第一学期', 'code': 'A1', 'name': '代数', 'score': '90',
         'credits': '3', 'usual': '', 'final': '', 'status': '待补充'}]


class ServerTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {k: '' for k in os.environ if k.startswith('GRADE_WATCH_')})
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in [k for k in os.environ if k.startswith('GRADE_WATCH_')]:
            os.environ.pop(key)
        self.root = temp_root('server-')
        self.addCleanup(remove_root, self.root)
        self.fetcher = lambda cfg: [dict(r) for r in ROWS]
        self.engine = Engine(self.root, fetcher=lambda cfg: self.fetcher(cfg))
        self.server = LocalServer(('127.0.0.1', 0), make_handler(self.engine, ROOT / 'web'))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.port = self.server.server_port

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
        self.engine.close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            payload = None
            if body is not None:
                payload = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
            conn.request(method, path, body=payload, headers=headers or {})
            response = conn.getresponse()
            data = response.read()
            return response.status, dict(response.getheaders()), data
        finally:
            conn.close()

    def get_json(self, path):
        status, _, data = self.request('GET', path)
        return status, json.loads(data)

    def post_json(self, path, body, **headers):
        base = {'X-Grade-Watch': '1', 'Content-Type': 'application/json'}
        base.update(headers)
        status, response_headers, data = self.request('POST', path, body, base)
        return status, json.loads(data), data

    def revision(self):
        status, data = self.get_json('/api/settings')
        self.assertEqual(status, 200)
        return data['data']['settings_revision']

    def test_status_static_and_export(self):
        status, data = self.get_json('/api/status')
        self.assertEqual(status, 200)
        self.assertTrue(data['ok'])
        self.assertFalse(data['data']['configured'])
        self.assertEqual(data['data']['grades'], [])
        status, headers, data = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn(b'<!doctype html>', data.lower())
        self.assertIn('Content-Security-Policy', headers)
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        status, headers, data = self.request('GET', '/api/export')
        self.assertEqual(status, 200)
        self.assertIn('text/csv', headers['Content-Type'])
        self.assertTrue(data.startswith('\ufeff'.encode('utf-8')))
        self.assertEqual(self.request('GET', '/nope')[0], 404)
        self.assertEqual(self.request('GET', '/api/artifact/csv')[0], 404)

    def test_artifact_download_and_unknown_key(self):
        out = self.root / 'data' / 'output'
        out.mkdir(parents=True, exist_ok=True)
        (out / '成绩数据.csv').write_bytes('a,b\n1,2\n'.encode('utf-8'))
        status, headers, data = self.request('GET', '/api/artifact/csv')
        self.assertEqual(status, 200)
        self.assertIn('attachment', headers['Content-Disposition'])
        self.assertEqual(data, 'a,b\n1,2\n'.encode('utf-8'))
        self.assertEqual(self.request('GET', '/api/artifact/secret')[0], 404)

    def test_settings_revision_secrets_and_stale_tab(self):
        revision = self.revision()
        status, data, raw = self.post_json('/api/settings', {**CAU, 'settings_revision': revision})
        self.assertEqual(status, 200)
        self.assertTrue(data['data']['has_password'])
        self.assertEqual(data['data']['password'], '')
        self.assertNotIn(b'secret', raw)
        new_revision = data['data']['settings_revision']
        self.assertNotEqual(new_revision, revision)
        stored = (self.root / 'data' / 'config.json').read_text('utf-8')
        self.assertIn('secret', stored)

        status, data, raw = self.post_json('/api/settings', {
            **CAU, 'route': 'cas', 'settings_revision': revision})
        self.assertEqual(status, 409)
        self.assertEqual(data['field'], 'settings_revision')
        self.assertNotIn(b'secret', raw)
        _, settings = self.get_json('/api/settings')
        self.assertEqual(settings['data']['route'], 'auto')
        self.assertEqual(settings['data']['password'], '')

    def test_post_security_checks(self):
        body = {'x': 1}
        base = {'X-Grade-Watch': '1', 'Content-Type': 'application/json'}
        status, _, _ = self.request('POST', '/api/check', None, {'Content-Type': 'application/json'})
        self.assertEqual(status, 403)
        status, _, _ = self.request('POST', '/api/check', None, {**base, 'Content-Type': 'text/plain'})
        self.assertEqual(status, 415)
        status, _, _ = self.request('POST', '/api/check', None, {**base, 'Host': 'evil.example'})
        self.assertEqual(status, 403)
        status, _, _ = self.request('POST', '/api/check', None, {**base, 'Origin': 'http://evil.example'})
        self.assertEqual(status, 403)
        status, data, _ = self.post_json('/api/check', {'extra': 1})
        self.assertEqual(status, 400)
        status, _, _ = self.request('POST', '/api/check', b'[]', base)
        self.assertEqual(status, 400)
        status, _, _ = self.request('POST', '/api/check', b'', {**base, 'Content-Length': '40000'})
        self.assertEqual(status, 413)
        status, data, _ = self.post_json('/api/unknown', {})
        self.assertEqual(status, 404)

    def test_probe_and_mail_test_do_not_save_settings(self):
        revision = self.revision()
        status, data, _ = self.post_json('/api/probe', {**CAU, 'settings_revision': revision})
        self.assertEqual(status, 200)
        self.assertEqual(data['data']['count'], 1)
        self.assertFalse((self.root / 'data' / 'config.json').exists())
        with patch('grade_watch.server.send_test_mail', return_value={'sent': True}) as mocked:
            status, data, _ = self.post_json('/api/test-mail', {**MAIL, 'settings_revision': revision})
        self.assertEqual(status, 200)
        self.assertEqual(data['data'], {'sent': True})
        cfg = mocked.call_args.args[0]
        self.assertEqual(cfg['smtp_password'], 'mail-secret')
        self.assertEqual(cfg['mail_to'], 'me@example.invalid')
        self.assertFalse((self.root / 'data' / 'config.json').exists())
        status, data, _ = self.post_json('/api/test-mail', {**MAIL, 'settings_revision': 'stale'})
        self.assertEqual(status, 409)
        mocked.assert_called_once()

    def test_reset_rotates_revision_and_clears_data(self):
        revision = self.revision()
        self.post_json('/api/settings', {**CAU, 'settings_revision': revision})
        status, data, _ = self.post_json('/api/reset', {})
        self.assertEqual(status, 200)
        self.assertNotEqual(data['data']['settings_revision'], revision)
        self.assertFalse(data['data']['has_password'])
        self.assertFalse((self.root / 'data' / 'config.json').exists())
        _, status_data = self.get_json('/api/status')
        self.assertFalse(status_data['data']['configured'])

    def test_concurrent_check_conflicts_and_checks_route(self):
        self.engine.update_settings(dict(CAU))
        started, release = threading.Event(), threading.Event()

        def fetcher(cfg):
            started.set()
            release.wait(5)
            return [dict(r) for r in ROWS]

        self.fetcher = fetcher
        status, data, _ = self.post_json('/api/check', {})
        self.assertEqual(status, 200)
        self.assertTrue(data['data']['busy'])
        self.assertTrue(started.wait(3))
        status, data, _ = self.post_json('/api/check', {})
        self.assertEqual(status, 409)
        release.set()
        deadline = time.time() + 3
        while self.engine.busy and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.engine.busy)
        status, data = self.get_json('/api/status')
        self.assertEqual(len(data['data']['grades']), 1)

    def test_shutdown_rejects_mutations(self):
        self.server.closing.set()
        try:
            status, data, _ = self.post_json('/api/settings', {**CAU, 'settings_revision': self.revision()})
            self.assertEqual(status, 503)
            status, data, _ = self.post_json('/api/check', {})
            self.assertEqual(status, 503)
        finally:
            self.server.closing.clear()
        self.assertFalse((self.root / 'data' / 'config.json').exists())

    def test_secrets_never_leak_in_errors_or_status(self):
        revision = self.revision()
        status, data, raw = self.post_json('/api/settings', {
            'username': '20240001', 'password': 'secret', 'proxy': 'http://user:topsecret@127.0.0.1:1080',
            'settings_revision': revision})
        self.assertEqual(status, 400)
        self.assertNotIn(b'topsecret', raw)
        self.assertNotIn(b'secret', raw)
        status, data, raw = self.post_json('/api/probe', {
            **CAU, 'password': 'secret', 'proxy': 'socks5h://127.0.0.1:1080', 'settings_revision': revision})
        self.assertEqual(status, 200)
        self.assertNotIn(b'secret', raw);


if __name__ == '__main__':
    unittest.main()
