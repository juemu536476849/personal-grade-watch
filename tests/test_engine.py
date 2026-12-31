import os
import threading
import time
import unittest
from unittest.mock import patch

from grade_watch.engine import Engine
from tests._support import remove_root, temp_root

CAU = {'username': '20240001', 'password': 'secret', 'route': 'auto'}
MAIL = {'mail_enabled': True, 'smtp_host': 'smtp.example.invalid', 'smtp_port': 465,
        'smtp_username': 'from@example.invalid', 'smtp_password': 'mail-secret',
        'mail_to': 'me@example.invalid'}


def row(code='A1', name='代数', score='85', **extra):
    return {'term': '2024-2025学年第一学期', 'code': code, 'name': name,
            'score': score, 'credits': '3', 'usual': '', 'final': '', 'status': '待补充', **extra}


class EngineTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {k: '' for k in os.environ if k.startswith('GRADE_WATCH_')})
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in [k for k in os.environ if k.startswith('GRADE_WATCH_')]:
            os.environ.pop(key)
        self.root = temp_root('engine-')
        self.addCleanup(remove_root, self.root)
        self.sent = []
        self.fetched = []

    def make(self, rows=None, error=None, notifier=None):
        def fetcher(cfg):
            self.fetched.append(cfg['username'])
            if error is not None:
                raise error
            return rows
        engine = Engine(self.root, fetcher=fetcher, notifier=notifier or (lambda c, ch, g: self.sent.append(ch) or True))
        return engine

    def configure(self, engine, **extra):
        engine.update_settings({**CAU, **extra})
        return engine

    def test_first_snapshot_is_baseline_and_confirmation_required(self):
        rows = [row()]
        engine = self.make(rows)
        self.configure(engine, confirm_rounds=2)
        status = engine.check()
        self.assertEqual(status['grades'], rows)
        self.assertEqual(status['changes'], [])
        self.assertEqual(status['pending_count'], 0)
        self.assertEqual(self.sent, [])

        changed = [row(score='90')]
        engine.fetcher = lambda cfg: changed
        first = engine.check()
        self.assertEqual(first['grades'], rows)
        self.assertEqual(first['pending_count'], 1)
        self.assertEqual(first['pending_required'], 2)
        second = engine.check()
        self.assertEqual(second['grades'], changed)
        self.assertEqual(second['pending_count'], 0)
        self.assertEqual(second['changes'][0]['kind'], 'updated')
        self.assertEqual(second['changes'][0]['before']['score'], '85')
        self.assertEqual(second['changes'][0]['after']['score'], '90')
        self.assertEqual(self.sent, [])
        self.assertEqual(engine.check()['changes'][0]['after']['score'], '90')

    def test_failure_resets_confirmation_and_keeps_old_grades(self):
        rows = [row()]
        engine = self.make(rows)
        self.configure(engine, confirm_rounds=2)
        engine.check()
        engine.fetcher = lambda cfg: [row(score='90')]
        engine.check()
        self.assertEqual(engine.pending_count, 1)
        engine.fetcher = lambda cfg: (_ for _ in ()).throw(RuntimeError('boom'))
        status = engine.check()
        self.assertEqual(status['grades'], rows)
        self.assertTrue(status['last_error'].startswith('检查失败'))
        self.assertEqual(status['pending_count'], 0)
        engine.fetcher = lambda cfg: [row(score='90')]
        status = engine.check()
        self.assertEqual(status['pending_count'], 1)
        self.assertEqual(status['grades'], rows)

    def test_sharp_drop_requires_three_rounds(self):
        rows = [row('A1', '甲'), row('A2', '乙'), row('A3', '丙')]
        engine = self.make(rows)
        self.configure(engine, confirm_rounds=1)
        engine.check()
        engine.fetcher = lambda cfg: [rows[0]]
        status = engine.check()
        self.assertEqual(status['pending_required'], 3)
        self.assertEqual(status['pending_count'], 1)
        self.assertEqual(len(status['grades']), 3)
        engine.check()
        status = engine.check()
        self.assertEqual(len(status['grades']), 1)
        self.assertEqual({c['kind'] for c in status['changes']}, {'removed'})
        self.assertEqual(len(status['changes']), 2)

    def test_outbox_retries_even_when_fetch_fails(self):
        attempts = []

        def notifier(cfg, changes, grades):
            attempts.append(len(grades))
            return len(attempts) >= 2

        engine = self.make([row()], notifier=notifier)
        self.configure(engine, confirm_rounds=1, **MAIL)
        engine.check()
        engine.fetcher = lambda cfg: [row(score='90')]
        status = engine.check()
        self.assertEqual(status['notification']['pending'], 1)
        self.assertEqual(len(attempts), 1)
        engine.fetcher = lambda cfg: (_ for _ in ()).throw(RuntimeError('offline'))
        status = engine.check()
        self.assertEqual(status['notification']['pending'], 0)
        self.assertEqual(status['notification']['last_error'], '')
        self.assertEqual(len(attempts), 2)
        self.assertEqual(status['grades'], [row(score='90')])
        self.assertFalse((self.root / 'data' / 'state.json').read_text('utf-8').count('offline'))

    def test_failed_notification_keeps_queue_and_error(self):
        engine = self.make([row()], notifier=lambda c, ch, g: (_ for _ in ()).throw(OSError('smtp down')))
        self.configure(engine, confirm_rounds=1, **MAIL)
        engine.check()
        engine.fetcher = lambda cfg: [row(score='90')]
        status = engine.check()
        self.assertEqual(status['notification']['pending'], 1)
        self.assertTrue(status['notification']['last_error'].startswith('邮件投递未确认'))
        self.assertEqual(status['grades'], [row(score='90')])

    def test_mail_identity_change_clears_outbox_but_keeps_baseline(self):
        engine = self.make([row()], notifier=lambda c, ch, g: False)
        self.configure(engine, confirm_rounds=1, **MAIL)
        engine.check()
        engine.fetcher = lambda cfg: [row(score='90')]
        engine.check()
        self.assertEqual(len(engine.state['outbox']), 1)
        engine.update_settings({'mail_to': 'other@example.invalid'})
        self.assertEqual(engine.state['outbox'], [])
        self.assertEqual(engine.state['grades'], [row(score='90')])
        self.assertEqual(engine.state['changes'][0]['kind'], 'updated')

    def test_account_change_clears_baseline_and_requires_new_password(self):
        engine = self.make([row()])
        self.configure(engine)
        engine.check()
        with self.assertRaises(ValueError):
            engine.update_settings({'username': '20240002'})
        engine.update_settings({'username': '20240002', 'password': 'new-secret'})
        self.assertEqual(engine.state['grades'], [])
        self.assertEqual(engine.state['changes'], [])
        self.assertFalse(engine.state['outbox'])

    def test_reset_clears_settings_state_and_artifacts(self):
        engine = self.make([row()])
        self.configure(engine)
        engine.check()
        out = self.root / 'data' / 'output'
        out.mkdir(parents=True, exist_ok=True)
        (out / '成绩数据.csv').write_text('x', encoding='utf-8')
        (out / 'extra.txt').write_text('keep', encoding='utf-8')
        result = engine.reset()
        self.assertFalse(result['has_password'])
        self.assertEqual(engine.status()['grades'], [])
        self.assertFalse((self.root / 'data' / 'config.json').exists())
        self.assertFalse((self.root / 'data' / 'state.json').exists())
        self.assertFalse((out / '成绩数据.csv').exists())
        self.assertTrue((out / 'extra.txt').exists())

    def test_malformed_state_fails_closed(self):
        engine = self.make([row()])
        self.configure(engine)
        engine.check()
        state_path = self.root / 'data' / 'state.json'
        state = state_path.read_text('utf-8').replace('"grades"', '"grades"', 1)
        state_path.write_text(state.replace('"score": "85"', '"score": ""'), 'utf-8')
        with self.assertRaises(ValueError):
            Engine(self.root)
        state_path.write_text('{not json', 'utf-8')
        with self.assertRaises(ValueError):
            Engine(self.root)

    def test_request_check_is_mutex_and_close_waits(self):
        started, release = threading.Event(), threading.Event()

        def fetcher(cfg):
            started.set()
            release.wait(5)
            return [row()]

        engine = Engine(self.root, fetcher=fetcher)
        self.configure(engine)
        first = engine.request_check()
        self.assertTrue(first['busy'])
        self.assertTrue(started.wait(2))
        with self.assertRaises(RuntimeError):
            engine.request_check()
        release.set()
        engine.worker.join(3)
        self.assertFalse(engine.status()['busy'])
        self.assertEqual(len(engine.status()['grades']), 1)
        engine.close()
        with self.assertRaises(RuntimeError):
            engine.check()

    def test_start_stop_monitor_loop(self):
        engine = self.make([row()])
        self.configure(engine, interval_seconds=60)
        status = engine.start()
        self.assertTrue(status['running'])
        deadline = time.time() + 3
        while not engine.status()['grades'] and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(engine.status()['grades']), 1)
        engine.stop()
        deadline = time.time() + 3
        while engine.status()['running'] and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(engine.status()['running'])
        engine.close()

    def test_unconfigured_engine_rejects_check_and_start(self):
        engine = self.make([row()])
        with self.assertRaises(ValueError):
            engine.check()
        with self.assertRaises(ValueError):
            engine.start()
        self.assertFalse(engine.status()['configured'])


if __name__ == '__main__':
    unittest.main()
