import csv
import http.client
import io
import json
import threading
import unittest
from unittest.mock import Mock

from grade_watch.engine import Engine
from grade_watch.server import LocalServer, make_handler
from tests.test_engine import MAIL_SECRET, OfflineCase, SCHOOL_SECRET, row


class ServerTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.fetcher = Mock(return_value=[row()])
        self.notifier = Mock(return_value=True)
        self.addCleanup(self.notifier.assert_not_called)
        self.engine = Engine(self.root, fetcher=self.fetcher, notifier=self.notifier)
        self.engine.update_settings({'source': 'demo'})
        web = self.root / 'web'
        web.mkdir()
        (web / 'index.html').write_text('<title>Offline fixture</title>', encoding='utf-8')
        (self.root / 'outside.txt').write_text('private-marker-fixture', encoding='utf-8')
        self.server = LocalServer(('127.0.0.1', 0), make_handler(self.engine, web))
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_port
        self.server_thread = threading.Thread(target=self.server.serve_forever,
                                              kwargs={'poll_interval': .02}, daemon=True)
        self.server_thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server_thread.join(5)
        self.assertFalse(self.server_thread.is_alive())

    def request(self, method, path, *, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def post(self, path, payload=None, *, headers=None):
        return self.request('POST', path, body=json.dumps({} if payload is None else payload),
                            headers={'X-Grade-Watch': '1', 'Content-Type': 'application/json; charset=utf-8',
                                     **(headers or {})})

    def assert_response(self, result, status):
        actual, headers, body = result
        self.assertEqual(actual, status, body)
        self.assertTrue(headers['Content-Type'].startswith('application/json'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        answer = json.loads(body)
        self.assertEqual(answer['ok'], status < 400)
        self.assertIn('data' if status < 400 else 'error', answer)
        return answer.get('data')

    def test_status_static_index_and_csv_export(self):
        self.fetcher.return_value = [{**row(), 'name': '=1+1'}]
        self.engine.check()
        status = self.assert_response(self.request('GET', '/api/status'), 200)
        self.assertEqual(status['source'], 'demo')
        self.assertTrue(status['baseline_ready'])
        self.assertEqual(status['grades'][0]['name'], '=1+1')
        code, headers, body = self.request('GET', '/')
        self.assertEqual(code, 200)
        self.assertTrue(headers['Content-Type'].startswith('text/html'))
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(body, b'<title>Offline fixture</title>')
        code, headers, body = self.request('GET', '/api/export')
        self.assertEqual(code, 200)
        self.assertTrue(headers['Content-Type'].startswith('text/csv'))
        self.assertEqual(headers['Content-Disposition'], 'attachment; filename="grades.csv"')
        self.assertEqual(list(csv.DictReader(io.StringIO(body.decode('utf-8-sig')))),
                         [{**row(), 'name': "'=1+1"}])

    def test_single_user_api_rejects_accounts_and_user_without_partial_update(self):
        for key, value in [('accounts', []), ('user', 'nobody')]:
            for path in ('/api/settings', '/api/check', '/api/start', '/api/stop'):
                with self.subTest(path=path, key=key):
                    payload = {key: value}
                    if path == '/api/settings':
                        payload['interval_seconds'] = 60
                    self.assert_response(self.post(path, payload), 400)
        settings = self.assert_response(self.request('GET', '/api/settings'), 200)
        self.assertNotIn('accounts', settings)
        self.assertNotIn('user', settings)
        self.assertEqual(settings['interval_seconds'], 900)
        self.assertFalse(self.engine.status()['running'])
        self.fetcher.assert_not_called()

    def test_only_local_host_and_approved_origin_and_post_header_are_accepted(self):
        local = f'127.0.0.1:{self.port}'
        localhost = f'localhost:{self.port}'
        for headers in ({'Host': f'example.invalid:{self.port}'}, {'Host': '127.0.0.1:0'}, {'Host': ''},
                        {'Origin': 'http://example.invalid'}, {'Origin': 'null'},
                        {'Origin': f'https://{local}'}, {'Origin': 'http://127.0.0.1:0'},
                        {'Host': localhost, 'Origin': f'http://{local}'},
                        {'Host': local, 'Origin': f'http://{localhost}'}):
            with self.subTest(headers=headers):
                self.assert_response(self.request('GET', '/api/status', headers=headers), 403)
                self.assert_response(self.post('/api/settings', {'interval_seconds': 60}, headers=headers), 403)
        for headers in ({}, {'X-Grade-Watch': '0'}, {'X-Grade-Watch': 'true'}):
            self.assert_response(self.request('POST', '/api/settings', body='{"interval_seconds":60}',
                                              headers={'Content-Type': 'application/json', **headers}), 403)
        self.assertEqual(self.engine.status()['interval_seconds'], 900)
        for host in (local, localhost):
            headers = {'Host': host, 'Origin': f'http://{host}'}
            self.assert_response(self.request('GET', '/api/status', headers=headers), 200)
            result = self.assert_response(self.post('/api/settings', {'interval_seconds': 60}, headers=headers), 200)
            self.assertEqual(result['interval_seconds'], 60)

    def test_settings_revision_rejects_a_stale_tab_without_writing(self):
        initial = self.assert_response(self.request('GET', '/api/settings'), 200)
        updated = self.assert_response(self.post('/api/settings', {
            'settings_revision': initial['settings_revision'], 'interval_seconds': 60,
        }), 200)
        self.assertNotEqual(updated['settings_revision'], initial['settings_revision'])
        self.assert_response(self.post('/api/settings', {
            'settings_revision': initial['settings_revision'], 'interval_seconds': 120,
        }), 409)
        self.assertEqual(self.engine.status()['interval_seconds'], 60)

    def test_shutdown_closes_mutating_endpoints_before_draining(self):
        self.server.closing.set()
        for path in ('/api/check', '/api/start', '/api/stop', '/api/settings'):
            self.assert_response(self.post(path), 503)
        self.assert_response(self.request('GET', '/api/status'), 200)
        self.fetcher.assert_not_called()

    def test_post_rejects_wrong_media_type_size_and_bad_json(self):
        base = {'X-Grade-Watch': '1'}
        for headers in (base, {**base, 'Content-Type': 'text/plain'}, {**base, 'Content-Type': 'application/x-www-form-urlencoded'}):
            self.assert_response(self.request('POST', '/api/settings', body='{}', headers=headers), 415)
        json_headers = {**base, 'Content-Type': 'application/json'}
        for length in ('32769', '-1'):
            self.assert_response(self.request('POST', '/api/settings', body=b'',
                                              headers={**json_headers, 'Content-Length': length}), 413)
        for body in (b'', b'{', b'{"username":"\xff"}', b'null', b'[]', b'"text"'):
            self.assert_response(self.request('POST', '/api/settings', body=body, headers=json_headers), 400)
        self.assert_response(self.post('/api/settings', {'source': 'demo'}), 200)
        self.fetcher.assert_not_called()

    def test_unknown_and_non_whitelisted_paths_do_not_serve_files(self):
        for path in ('/unknown', '/api/unknown', '/outside.txt', '/../outside.txt', '/%2e%2e/outside.txt'):
            with self.subTest(path=path):
                result = self.request('GET', path)
                self.assert_response(result, 404)
                self.assertNotIn(b'private-marker-fixture', result[2])
        self.assert_response(self.post('/api/unknown'), 404)

    def test_secrets_never_echo_in_settings_status_or_rejected_requests(self):
        def verify(result, status):
            for secret in (SCHOOL_SECRET.strip(), MAIL_SECRET):
                self.assertNotIn(secret.encode(), result[2])
            return self.assert_response(result, status)

        settings = verify(self.post('/api/settings', dict(password=SCHOOL_SECRET, smtp_password=MAIL_SECRET)), 200)
        for key in ('password', 'smtp_password'):
            self.assertTrue(settings['has_' + key])
            self.assertEqual(settings[key], '')
        verify(self.request('GET', '/api/status'), 200)
        verify(self.request('GET', '/api/settings'), 200)
        verify(self.post('/api/settings', {'unknown_field': SCHOOL_SECRET, 'smtp_password': MAIL_SECRET}), 400)
        verify(self.request('POST', '/api/settings', body=b'{"smtp_password":"' + MAIL_SECRET.encode(),
                            headers={'X-Grade-Watch': '1', 'Content-Type': 'application/json'}), 400)
        blank = verify(self.post('/api/settings', dict(password='', smtp_password='')), 200)
        self.assertTrue(blank['has_password'])
        self.assertTrue(blank['has_smtp_password'])
        cleared = verify(self.post('/api/settings', dict(clear_password=True, clear_smtp_password=True)), 200)
        self.assertFalse(cleared['has_password'])
        self.assertFalse(cleared['has_smtp_password'])

    def test_concurrent_check_endpoint_conflicts_while_worker_is_in_flight(self):
        entered, release = threading.Event(), threading.Event()

        def fetch(_):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('fixture release not signaled')
            return [row()]

        def finish_worker():
            release.set()
            if self.engine.worker is not None:
                self.engine.worker.join(5)
                self.assertFalse(self.engine.worker.is_alive())

        self.addCleanup(finish_worker)
        self.fetcher.side_effect = fetch
        self.assertTrue(self.assert_response(self.post('/api/check'), 200)['busy'])
        self.assertTrue(entered.wait(5))
        self.assert_response(self.post('/api/check'), 409)
        self.assert_response(self.post('/api/start'), 409)
        self.assert_response(self.post('/api/settings', {'interval_seconds': 60}), 409)
        finish_worker()
        status = self.assert_response(self.request('GET', '/api/status'), 200)
        self.assertFalse(status['busy'])
        self.assertEqual(status['grades'], [row()])
        self.fetcher.assert_called_once()


if __name__ == '__main__':
    unittest.main()
