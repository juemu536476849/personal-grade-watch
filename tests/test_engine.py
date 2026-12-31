import json
import os
import shutil
import smtplib
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from grade_watch.config import Settings, validate
from grade_watch.engine import Engine, normalize
from grade_watch.lock import InstallationLock


REPO_ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = REPO_ROOT / '.test-work'
SCHOOL_SECRET = ' synthetic-school-secret '
MAIL_SECRET = 'synthetic-mail-secret'
MAIL = dict(mail_enabled=True, smtp_host='smtp.example.invalid',
            smtp_username='sender@example.invalid', smtp_password=MAIL_SECRET,
            mail_to='receiver@example.invalid')


def row(code='A', score='85'):
    return dict(term='2026-1', code=code, name=f'示例课程 {code}', score=score, credits='2')


class OfflineCase(unittest.TestCase):
    def setUp(self):
        WORK_ROOT.mkdir(exist_ok=True)
        self.root = WORK_ROOT / uuid4().hex
        # Inherit the workspace ACL instead of creating a private 0700 DACL on Windows.
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('GRADE_WATCH_')}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        for name in ('SMTP', 'SMTP_SSL'):
            blocked = self.enterContext(patch.object(smtplib, name, side_effect=AssertionError('禁止真实 SMTP')))
            self.addCleanup(blocked.assert_not_called)


class SettingsTests(OfflineCase):
    def test_preview_is_read_only_and_enforces_update_scope(self):
        settings = Settings(self.root)
        payload = dict(source='http', login_url='https://one.invalid/login', username='fixture',
                       password=SCHOOL_SECRET, **MAIL)
        with patch('grade_watch.config.atomic_json') as write:
            preview = settings.preview(payload)
            write.assert_not_called()
        self.assertFalse(settings.path.exists())
        self.assertEqual(settings.values['source'], 'csv')
        settings.update(payload)
        self.assertEqual(preview, settings.effective())
        saved = settings.path.read_bytes()
        for bad in (None, {'_session_cookie': 'x'}, {'interval_seconds': 0},
                    {'username': 'other', 'password': ''}, {'smtp_host': 'other.invalid'}):
            with self.assertRaises(ValueError):
                settings.preview(bad)
        self.assertEqual(settings.preview({'password': ''}), preview)
        self.assertEqual(settings.preview({'clear_password': True})['password'], '')
        self.assertEqual(settings.effective(), preview)
        self.assertEqual(settings.path.read_bytes(), saved)

    def test_preview_cannot_move_environment_or_masked_stored_password(self):
        Settings(self.root).update(dict(login_url='https://one.invalid', password='local-secret'))
        for secret in ('', SCHOOL_SECRET):
            with patch.dict(os.environ, GRADE_WATCH_PASSWORD=secret):
                settings = Settings(self.root)
            self.assertEqual(settings.preview({})['password'], secret)
            with self.assertRaises(ValueError):
                settings.preview({'login_url': 'https://two.invalid'})
            self.assertEqual(settings.preview({'login_url': 'https://two.invalid', 'clear_password': True})['password'], '')

    def test_auto_start_and_secret_origin_flags(self):
        with patch.dict(os.environ, GRADE_WATCH_PASSWORD=SCHOOL_SECRET):
            settings = Settings(self.root)
        form = settings.public()
        self.assertTrue(form['password_from_env'])
        self.assertFalse(form['smtp_password_from_env'])
        self.assertFalse(form['auto_start'])
        settings.update({**form, 'auto_start': True})
        self.assertTrue(Settings(self.root).public()['auto_start'])
        with self.assertRaises(ValueError):
            settings.preview({'auto_start': 1})

    def test_session_preview_scope_clear_and_switch_do_not_restore_environment(self):
        cfg = dict(source='http', route='session', grade_url='https://one.invalid/g')
        with patch.dict(os.environ, GRADE_WATCH_COOKIE='old-cookie', GRADE_WATCH_COOKIE_ORIGIN='https://one.invalid'):
            settings = Settings(self.root)
        form = dict(cfg, session_cookie='sid=memory-only')
        for bad in (123, ' ', 'sid=a\nspoof', 'sid=汉字', 'a' * 16385):
            with self.assertRaises(ValueError):
                settings.preview(dict(form, session_cookie=bad))
        preview = settings.preview(form)
        self.assertEqual(preview['_session_origin'], 'https://one.invalid')
        self.assertEqual(settings.effective()['_session_cookie'], 'old-cookie')
        self.assertFalse(settings.path.exists())
        public = settings.update(form)
        self.assertTrue(public['has_session_cookie'])
        self.assertNotIn('session_cookie', public)
        self.assertNotIn('memory-only', settings.path.read_text('utf-8'))
        with patch.dict(os.environ, GRADE_WATCH_COOKIE='old-cookie', GRADE_WATCH_COOKIE_ORIGIN='https://one.invalid'):
            restarted = Settings(self.root)
            self.assertFalse(restarted.public()['has_session_cookie'])
            self.assertTrue(restarted.update({'session_cookie': 'sid=replaced'})['has_session_cookie'])
            self.assertFalse(restarted.update({'source': 'csv', 'csv_path': 'fixture.csv'})['has_session_cookie'])
            restarted = Settings(self.root)
            self.assertFalse(restarted.update(cfg)['has_session_cookie'])
        self.assertEqual(settings.preview(public), preview)
        self.assertEqual(settings.preview({'session_cookie': '', 'grade_url': 'https://ONE.invalid:443/list'})['_session_cookie'], 'sid=memory-only')
        for operation in (settings.preview, settings.update):
            with self.assertRaises(ValueError):
                operation({'grade_url': 'https://two.invalid/list'})
        self.assertFalse(settings.preview({'clear_session_cookie': True})['_session_cookie'])
        self.assertEqual(settings.effective(), preview)
        for patch_cfg in ({'clear_session_cookie': True}, {'route': 'direct'}, {'source': 'demo'}):
            settings.update(form)
            self.assertFalse(settings.update(patch_cfg)['has_session_cookie'])
            self.assertFalse(settings.update(cfg)['has_session_cookie'])

    def test_validate_rejects_unknown_and_invalid_fields(self):
        invalid = [
            {'accounts': []}, {'user': 'anonymous'}, {'grade_url': 5}, {'csv_path': 'a\x00b'},
            {'username': 'line\nbreak'}, {'password': 'line\rbreak'}, {'csv_path': 'x' * 4097},
            {'source': 'unrecognized'}, {'route': 'unrecognized'}, {'mail_enabled': 1},
            {'interval_seconds': 59}, {'interval_seconds': 86401}, {'interval_seconds': '60'},
            {'confirm_rounds': True}, {'confirm_rounds': 0}, {'confirm_rounds': 11},
            {'smtp_port': False}, {'smtp_port': 0}, {'smtp_port': 65536},
            {'grade_url': 'http://school.example.invalid/grades'},
            {'login_url': 'https://fake:synthetic@school.example.invalid/login'},
            {'cas_url': 'https://school.example.invalid/login#fragment'},
            {'proxy': 'socks5h://example.invalid'}, {'proxy': 'http://example.invalid:bad'},
            {'proxy': 'http://fake:synthetic@example.invalid:8080'}, {'mail_enabled': True},
            {**MAIL, 'mail_to': 'one@example.invalid,two@example.invalid'},
        ]
        for i, payload in enumerate(invalid):
            with self.subTest(case=i, fields=list(payload)):
                with self.assertRaises(ValueError):
                    validate(payload)
        cfg = validate(dict(source='demo', interval_seconds=60, confirm_rounds=10, smtp_port=65535,
                            grade_url='  https://school.example.invalid/grades  ',
                            proxy='socks5h://proxy.example.invalid:8080'))
        self.assertEqual(cfg['grade_url'], 'https://school.example.invalid/grades')
        self.assertEqual(cfg['source'], 'demo')

    def test_public_redaction_and_blank_keeps_explicit_clear_removes_both(self):
        settings = Settings(self.root)
        public = settings.update(dict(source='demo', password=SCHOOL_SECRET, smtp_password=MAIL_SECRET))
        for key, secret in [('password', SCHOOL_SECRET), ('smtp_password', MAIL_SECRET)]:
            self.assertEqual(public[key], '')
            self.assertTrue(public['has_' + key])
            self.assertNotIn(secret.strip(), json.dumps(public))
        self.assertEqual(settings.effective()['password'], SCHOOL_SECRET)
        public = settings.update(dict(password='', smtp_password='', has_password=False, has_smtp_password=False))
        self.assertTrue(public['has_password'])
        self.assertTrue(public['has_smtp_password'])
        self.assertEqual(Settings(self.root).effective()['smtp_password'], MAIL_SECRET)
        with self.assertRaises(ValueError):
            settings.update(dict(clear_password='true', source='csv'))
        self.assertEqual(settings.effective()['source'], 'demo')
        public = settings.update(dict(clear_password=True, clear_smtp_password=True))
        for key in ('password', 'smtp_password'):
            self.assertEqual(public[key], '')
            self.assertFalse(public['has_' + key])
            self.assertEqual(Settings(self.root).effective()[key], '')

    def test_environment_secrets_are_effective_but_never_published_or_persisted(self):
        with patch.dict(os.environ, GRADE_WATCH_PASSWORD=SCHOOL_SECRET, GRADE_WATCH_SMTP_PASSWORD=MAIL_SECRET):
            settings = Settings(self.root)
            public = settings.update(dict(source='demo', clear_password=True, clear_smtp_password=True))
            for key, value in [('password', SCHOOL_SECRET), ('smtp_password', MAIL_SECRET)]:
                self.assertEqual(public[key], '')
                self.assertTrue(public['has_' + key])
                self.assertEqual(settings.effective()[key], value)
                self.assertEqual(json.loads(settings.path.read_text('utf-8'))[key], '')


class InstallationLockTests(OfflineCase):
    def test_duplicate_lock_refused_until_original_closes(self):
        first = InstallationLock(self.root)
        self.addCleanup(first.close)
        with self.assertRaises(RuntimeError):
            InstallationLock(self.root).close()
        first.close()
        InstallationLock(self.root).close()

    def test_lock_is_exclusive_across_processes(self):
        lock = InstallationLock(self.root)
        self.addCleanup(lock.close)
        probe = (
            'import sys\n'
            'from grade_watch.lock import InstallationLock\n'
            'try:\n'
            '    lock = InstallationLock(sys.argv[1])\n'
            'except RuntimeError:\n'
            '    sys.exit(42)\n'
            'lock.close()\n'
        )
        argv = [sys.executable, '-B', '-c', probe, str(self.root)]
        self.assertEqual(subprocess.run(argv, cwd=REPO_ROOT, timeout=10).returncode, 42)
        lock.close()
        self.assertEqual(subprocess.run(argv, cwd=REPO_ROOT, timeout=10).returncode, 0)


class NormalizationTests(unittest.TestCase):
    def test_aliases_trim_canonical_fields_and_sort_by_identity(self):
        self.assertEqual(normalize([
            {**row('B'), 'ignored': 'not returned'},
            {' 学期 ': ' 2026-1 ', '课程编号': ' A ', '课程名称': ' 示例课程 A ', '总评成绩': 85, '学分': 2},
        ]), [row('A'), row('B')])

    def test_invalid_rows_and_duplicate_identity_are_rejected(self):
        for data in ([], None, {}, (row(),), ['row'], [{}], [{**row(), 'name': ' '}],
                     [{**row(), 'score': None}], [{**row(), 'credits': '0' * 501}],
                     [row(), {**row(score='99'), 'name': ' 示例课程 A '}], [row()] * 10001):
            with self.subTest(kind=type(data).__name__, length=len(data) if data is not None else None):
                with self.assertRaises(ValueError):
                    normalize(data)


class EngineTests(OfflineCase):
    def new_engine(self, rows, *, source='demo', notifier=None, **config):
        fetcher = Mock(side_effect=rows)
        notifier = Mock(return_value=True) if notifier is None else notifier
        engine = Engine(self.root, fetcher=fetcher, notifier=notifier)
        cfg = {'source': source, **config}
        if source == 'csv':
            cfg['csv_path'] = 'synthetic.csv'
        engine.update_settings(cfg)
        return engine, fetcher, notifier

    def assert_unchanged(self, status, old):
        self.assertEqual(status['grades'], old)
        self.assertEqual(status['changes'], [])

    def test_first_snapshot_has_no_notification_and_two_successes_confirm_update(self):
        old, new = [row()], [row(score='91')]
        engine, fetcher, notifier = self.new_engine([old, new, new], source='csv', **MAIL)
        baseline = engine.check()
        self.assertTrue(baseline['baseline_ready'])
        self.assertIsNotNone(baseline['last_checked'])
        self.assert_unchanged(baseline, old)
        self.assert_unchanged(engine.check(), old)
        notifier.assert_not_called()
        status = engine.check()
        self.assertEqual(status['grades'], new)
        change, = status['changes']
        self.assertEqual((change['kind'], change['before'], change['after']), ('updated', old[0], new[0]))
        notifier.assert_called_once()
        for call in fetcher.call_args_list:
            self.assertEqual((call.args[0]['source'], call.args[0]['csv_path']), ('csv', 'synthetic.csv'))

    def test_fetch_failure_and_empty_snapshot_reset_confirmation_keep_old(self):
        old, new = [row()], [row(score='92')]
        engine, _, notifier = self.new_engine([old, new, OSError(SCHOOL_SECRET), new, [], new, new])
        self.assert_unchanged(engine.check(), old)
        for _ in range(2):
            self.assert_unchanged(engine.check(), old)
            self.assertEqual(engine.pending_count, 1)
            failed = engine.check()
            self.assert_unchanged(failed, old)
            self.assertTrue(failed['last_error'])
            self.assertNotIn(SCHOOL_SECRET.strip(), json.dumps(failed))
            self.assertEqual((engine.pending, engine.pending_count), (None, 0))
            self.assertEqual(json.loads(engine.path.read_text('utf-8'))['grades'], old)
        self.assert_unchanged(engine.check(), old)
        status = engine.check()
        self.assertEqual(status['grades'], new)
        self.assertFalse(status['last_error'])
        notifier.assert_not_called()

    def test_same_values_reordered_do_not_count_as_change(self):
        old = [row('A'), row('B', '91')]
        engine, _, notifier = self.new_engine([old, list(reversed(old)), list(reversed(old))], source='csv', **MAIL)
        for _ in range(3):
            self.assert_unchanged(engine.check(), old)
            self.assertEqual(engine.pending_count, 0)
        notifier.assert_not_called()

    def test_csv_encodings_and_safe_read_failure(self):
        path = self.root / 'private-synthetic.csv'
        engine = Engine(self.root)
        engine.update_settings(dict(csv_path=path.name))
        self.assertIsNone(engine.status()['last_attempt'])
        for encoding in ('gb18030', 'utf-8-sig', 'utf-8'):
            path.write_bytes('课程名称,成绩\r\n离散数学,优秀\r\n'.encode(encoding))
            status = engine.check()
            self.assertEqual(status['grades'][0]['name'], '离散数学')
            self.assertEqual(status['changes'], [])
        path.write_bytes(b'\xff')
        failed = engine.check()
        self.assertIn('编码', failed['last_error'])
        self.assertEqual(failed['last_checked'], status['last_checked'])
        path.unlink()
        failed = engine.check()
        self.assertIn('路径', failed['last_error'])
        self.assertTrue(failed['last_attempt'])
        self.assertEqual(failed['grades'], status['grades'])
        self.assertNotIn(path.name, json.dumps(failed))
        engine.update_settings(dict(source='demo'))
        self.assertIsNone(engine.status()['last_attempt'])

    def test_configuration_completeness_and_safe_feedback(self):
        engine = Engine(self.root, fetcher=Mock(side_effect=TimeoutError(SCHOOL_SECRET)))
        engine.update_settings(dict(csv_path='file.xlsx'))
        self.assertFalse(engine.configured())
        engine.update_settings(dict(source='http', route='cas', grade_url='https://grades.invalid/list',
                                    cas_url='https://cas.invalid/login', username='private-user', password='  '))
        self.assertFalse(engine.configured())
        engine.update_settings(dict(password=SCHOOL_SECRET))
        self.assertFalse(engine.configured())
        engine.update_settings(dict(login_url='https://other.invalid/service'))
        self.assertFalse(engine.configured())
        engine.update_settings(dict(login_url='https://grades.invalid/service'))
        self.assertTrue(engine.configured())
        status = engine.check()
        self.assertIn('网络', status['last_error'])
        self.assertIn('CAS', status['source_label'])
        for value in ('private-user', '.invalid', SCHOOL_SECRET.strip()):
            self.assertNotIn(value, json.dumps(status))

    def test_sharp_row_count_drop_confirms_deletions_only_on_third_round(self):
        old = [row(code) for code in 'ABCD']
        reduced = old[:2]
        engine, _, notifier = self.new_engine([old, reduced, reduced, reduced], confirm_rounds=2)
        self.assert_unchanged(engine.check(), old)
        for count in (1, 2):
            status = engine.check()
            self.assert_unchanged(status, old)
            self.assertEqual((status['pending_count'], status['pending_required']), (count, 3))
        status = engine.check()
        self.assertEqual((status['pending_count'], status['pending_required']), (0, 2))
        self.assertEqual(status['grades'], reduced)
        self.assertCountEqual([c['before'] for c in status['changes']], old[2:])
        self.assertTrue(all(c['kind'] == 'removed' and c['after'] is None for c in status['changes']))
        notifier.assert_not_called()

    def test_smtp_failure_does_not_rollback_and_persisted_outbox_retries_even_on_fetch_failure(self):
        old, new = [row()], [row(score='95')]
        notifier = Mock(side_effect=smtplib.SMTPException(MAIL_SECRET))
        engine, _, _ = self.new_engine([old, new, new], source='csv', notifier=notifier, **MAIL)
        engine.check()
        engine.check()
        status = engine.check()
        self.assertEqual(status['grades'], new)
        self.assertEqual(status['notification']['pending'], 1)
        self.assertTrue(status['notification']['last_error'])
        self.assertNotIn(MAIL_SECRET, json.dumps(status))
        queued = json.loads(engine.path.read_text('utf-8'))
        self.assertEqual(queued['grades'], new)
        self.assertEqual(len(queued['outbox']), 1)
        self.assertEqual(notifier.call_count, 1)

        retry = Mock(return_value=True)
        restarted = Engine(self.root, fetcher=Mock(side_effect=[OSError('fixture failure'), new]), notifier=retry)
        self.assertEqual(restarted.status()['notification']['pending'], 1)
        status = restarted.check()
        self.assertEqual(status['grades'], new)
        self.assertTrue(status['last_error'])
        self.assertEqual(status['notification'], dict(enabled=True, pending=0, last_error=''))
        retry.assert_called_once()
        self.assertEqual(retry.call_args.args[1], notifier.call_args.args[1])
        self.assertEqual(retry.call_args.args[0]['mail_to'], MAIL['mail_to'])
        self.assertEqual(json.loads(restarted.path.read_text('utf-8'))['outbox'], [])
        restarted.check()
        retry.assert_called_once()

    def test_disabled_and_demo_do_not_queue_or_call_notifier(self):
        old, new = [row()], [row(score='97')]
        for source in ('csv', 'demo'):
            with self.subTest(source=source):
                config = {**MAIL, 'mail_enabled': source == 'demo'}
                engine, _, notifier = self.new_engine([old, new, new], source=source, **config)
                engine.check()
                engine.check()
                status = engine.check()
                self.assertEqual(status['grades'], new)
                self.assertEqual(len(status['changes']), 1)
                self.assertEqual(status['notification']['pending'], 0)
                self.assertEqual(json.loads(engine.path.read_text('utf-8'))['outbox'], [])
                notifier.assert_not_called()

    def test_switching_mail_route_clears_outbox_without_clearing_baseline(self):
        old, new = [row()], [row(score='95')]
        notifier = Mock(side_effect=smtplib.SMTPException(MAIL_SECRET))
        engine, _, _ = self.new_engine([old, new, new, new], source='csv', notifier=notifier, **MAIL)
        for _ in range(3):
            engine.check()
        before = engine.status()
        self.assertEqual(before['notification']['pending'], 1)
        engine.update_settings({'mail_to': 'new-receiver@example.invalid'})
        status = engine.status()
        self.assertEqual(status['grades'], new)
        self.assertEqual(status['changes'], before['changes'])
        self.assertEqual(status['notification'], dict(enabled=True, pending=0, last_error=''))
        self.assertEqual(json.loads(engine.path.read_text('utf-8'))['outbox'], [])
        engine.check()
        notifier.assert_called_once()

    def test_changing_source_identity_clears_baseline_changes_pending_and_outbox(self):
        old, new, candidate, replacement = [row()], [row(score='90')], [row(score='91')], [row('B')]
        notifier = Mock(side_effect=smtplib.SMTPException(MAIL_SECRET))
        engine, _, _ = self.new_engine([old, new, new, candidate, replacement], source='csv', notifier=notifier, **MAIL)
        for _ in range(4):
            engine.check()
        self.assertEqual(engine.pending_count, 1)
        self.assertEqual(engine.status()['notification']['pending'], 1)
        identity = engine.state['identity']
        engine.update_settings({'csv_path': 'other-synthetic.csv'})
        self.assertNotEqual(engine.state['identity'], identity)
        self.assertEqual((engine.pending, engine.pending_count), (None, 0))
        self.assertEqual(engine.status()['notification']['pending'], 0)
        self.assertFalse(engine.status()['baseline_ready'])
        self.assert_unchanged(engine.status(), [])
        engine.check()
        self.assert_unchanged(engine.status(), replacement)
        engine.update_settings({'source': 'demo'})
        self.assert_unchanged(engine.status(), [])

    def test_pending_confirmation_does_not_survive_restart(self):
        old, new = [row()], [row(score='93')]
        engine, _, _ = self.new_engine([old, new])
        engine.check()
        engine.check()
        self.assertEqual(engine.pending_count, 1)
        saved = json.loads(engine.path.read_text('utf-8'))
        self.assertEqual(saved['grades'], old)
        self.assertNotIn('pending', saved)
        self.assertNotIn('pending_count', saved)
        restarted = Engine(self.root, fetcher=Mock(side_effect=[new, new]))
        self.assertEqual((restarted.pending, restarted.pending_count), (None, 0))
        self.assert_unchanged(restarted.check(), old)
        self.assertEqual(restarted.check()['grades'], new)

    def test_builtin_demo_is_enabled_only_explicitly_and_clearly_marked(self):
        engine = Engine(self.root)
        self.assertFalse(engine.configured())
        with self.assertRaises(ValueError):
            engine.check()
        engine.update_settings({'source': 'demo'})
        status = engine.check()
        self.assertEqual(status['source'], 'demo')
        grade = status['grades'][0]
        self.assertIn('非真实成绩', grade['name'])
        self.assertEqual(grade['code'], 'DEMO-01')
        self.assertGreaterEqual(len({r['name'] for r in status['grades']}), 5)
        self.assertTrue(all(r['code'].startswith('DEMO-') for r in status['grades']))
        self.assertEqual(status['changes'], [])
        self.assertEqual(engine.check()['pending_count'], 1)
        updated = engine.check()
        change, = updated['changes']
        self.assertEqual(change['kind'], 'updated')
        self.assertNotEqual(change['before']['score'], change['after']['score'])
        self.assertEqual(Engine(self.root).check()['changes'], updated['changes'])

    def test_real_monitor_start_stop_and_concurrent_checks_are_mutually_exclusive(self):
        entered, release = threading.Event(), threading.Event()

        def fetch(_):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('fixture release not signaled')
            return [row()]

        fetcher = Mock(side_effect=fetch)
        engine = Engine(self.root, fetcher=fetcher)
        engine.update_settings({'source': 'demo', 'interval_seconds': 60})

        def cleanup_monitor():
            engine.stop()
            release.set()
            if engine.thread is not None:
                engine.thread.join(5)
                self.assertFalse(engine.thread.is_alive())

        self.addCleanup(cleanup_monitor)
        self.assertTrue(engine.start()['running'])
        self.assertTrue(entered.wait(5))
        thread = engine.thread
        self.assertTrue(thread.is_alive())
        self.assertTrue(engine.start()['running'])
        self.assertIs(engine.thread, thread)
        self.assertTrue(engine.status()['busy'])
        with self.assertRaises(RuntimeError):
            engine.check()
        with self.assertRaises(RuntimeError):
            engine.request_check()
        with self.assertRaises(RuntimeError):
            engine.update_settings({'source': 'csv'})
        fetcher.assert_called_once()
        engine.stop()
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        status = engine.status()
        self.assertFalse(status['running'])
        self.assertFalse(status['busy'])
        self.assertIsNone(status['next_check'])
        self.assertEqual(status['grades'], [row()])
        fetcher.assert_called_once()


class RecoveryTests(OfflineCase):
    def session_engine(self, cookie):
        with patch.dict(os.environ, GRADE_WATCH_COOKIE=cookie,
                        GRADE_WATCH_COOKIE_ORIGIN='https://grades.example.invalid'):
            return Engine(self.root, fetcher=Mock(return_value=[row()]))

    def test_memory_session_rolls_back_with_state_and_never_reaches_disk(self):
        engine = Engine(self.root, fetcher=Mock(return_value=[row()]))
        engine.update_settings(dict(source='http', route='session', grade_url='https://grades.invalid/g',
                                    session_cookie='sid=private-one'))
        status = engine.check()
        self.assertTrue(status['configured'])
        with patch.object(engine, 'save', side_effect=OSError):
            with self.assertRaises(OSError):
                engine.update_settings({'session_cookie': 'sid=private-two'})
        self.assertEqual(engine.status(), status)
        self.assertEqual(engine.settings.effective()['_session_cookie'], 'sid=private-one')
        self.assertNotIn('private-', json.dumps([status, engine.settings.public()]))
        for path in (engine.path, engine.settings.path):
            self.assertNotIn('private-', path.read_text('utf-8'))
        self.assertFalse(Engine(self.root).configured())
        engine.update_settings({'session_cookie': 'sid=private-two'})
        self.assertFalse(engine.status()['baseline_ready'])

    def test_session_cookie_generation_and_environment_snapshot(self):
        cfg = dict(source='http', route='session', grade_url='https://grades.example.invalid/result')
        Settings(self.root).update(cfg)
        first = self.session_engine('TOKEN=one')
        first.check()
        with patch.dict(os.environ, GRADE_WATCH_COOKIE='TOKEN=changed'):
            self.assertEqual(first.settings.effective()['_session_cookie'], 'TOKEN=one')
        second = self.session_engine('TOKEN=two')
        self.assertFalse(second.status()['baseline_ready'])
        self.assertNotIn('TOKEN=', first.path.read_text('utf-8'))
        self.assertNotIn('TOKEN=', json.dumps(first.status()))
        self.assertNotIn('_session_cookie', first.settings.public())
        self.assertNotIn('TOKEN=', json.dumps(first.settings.public()))

    def test_session_missing_or_wrong_origin_not_configured(self):
        Settings(self.root).update(dict(source='http', route='session', grade_url='https://grades.example.invalid/result'))
        with patch.dict(os.environ, GRADE_WATCH_COOKIE='TOKEN=one', GRADE_WATCH_COOKIE_ORIGIN='https://other.example.invalid'):
            engine = Engine(self.root)
            self.assertFalse(engine.configured())
            with self.assertRaises(ValueError):
                engine.check()

    def test_state_save_failure_rolls_back_config_and_memory(self):
        engine = Engine(self.root, fetcher=Mock(return_value=[row()]))
        engine.update_settings(dict(source='demo', password='old'))
        engine.check()
        old_config = engine.settings.path.read_text('utf-8')
        old_state = engine.status()
        with patch.object(engine, 'save', side_effect=OSError('fixture denied')):
            with self.assertRaises(OSError):
                engine.update_settings(dict(source='csv', csv_path='new.csv', password='new'))
        self.assertEqual(engine.settings.path.read_text('utf-8'), old_config)
        self.assertEqual(engine.status(), old_state)

    def test_route_epoch_drops_old_recipient_batches_on_recovery(self):
        engine = Engine(self.root, fetcher=Mock(side_effect=[[row()], [row(score='90')]]), notifier=Mock(return_value=False))
        engine.update_settings(dict(source='csv', csv_path='fixture.csv', confirm_rounds=1, **MAIL))
        engine.check()
        engine.check()
        Settings(self.root).update({'mail_to': 'new@example.invalid'})
        recovered = Engine(self.root, fetcher=Mock(side_effect=OSError('fixture')), notifier=Mock())
        self.assertEqual(recovered.status()['notification']['pending'], 0)
        recovered.check()
        recovered.notifier.assert_not_called()

    def test_malformed_persisted_state_fails_closed(self):
        engine = Engine(self.root)
        engine.path.parent.mkdir(exist_ok=True)
        engine.path.write_text(json.dumps({'identity': engine.state['identity'], 'grades': [], 'changes': []}), encoding='utf-8')
        with self.assertRaises(ValueError):
            Engine(self.root)

    def test_credential_scope_change_requires_explicit_secret(self):
        settings = Settings(self.root)
        settings.update(dict(source='http', login_url='https://one.example.invalid/login', username='fixture', password='old'))
        with self.assertRaises(ValueError):
            settings.update(dict(login_url='https://two.example.invalid/login', password=''))
        settings.update(dict(login_url='https://two.example.invalid/login', password='new'))
        self.assertEqual(settings.effective()['password'], 'new')

    def test_atomic_failure_cleans_secret_temp(self):
        from grade_watch.config import atomic_json
        path = self.root / 'config.json'
        with patch('grade_watch.config.os.replace', side_effect=OSError('fixture')):
            with self.assertRaises(OSError):
                atomic_json(path, {'password': 'synthetic'})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_session_origin_requires_pure_origin(self):
        for origin in ('https://grades.example.invalid/path', 'https://grades.example.invalid/?x=1'):
            with patch.dict(os.environ, GRADE_WATCH_COOKIE_ORIGIN=origin):
                with self.assertRaises(ValueError):
                    Settings(self.root)

    def test_environment_credential_cannot_move_scope_implicitly(self):
        Settings(self.root).update(dict(source='http', login_url='https://one.example.invalid/login', username='fixture'))
        with patch.dict(os.environ, GRADE_WATCH_PASSWORD='environment-secret'):
            settings = Settings(self.root)
            with self.assertRaises(ValueError):
                settings.update({'login_url': 'https://two.example.invalid/login'})
            settings.update({'login_url': 'https://two.example.invalid/login', 'clear_password': True})
            self.assertEqual(settings.effective()['password'], '')

    def test_monitor_reservation_after_stop_is_rejected(self):
        engine = Engine(self.root, fetcher=Mock(return_value=[row()]))
        engine.update_settings({'source': 'demo'})
        engine.thread = threading.current_thread()
        engine.stop()
        with self.assertRaises(RuntimeError):
            engine.check()
        engine.fetcher.assert_not_called()
        engine.thread = None

    def test_close_rejects_new_work(self):
        engine = Engine(self.root)
        engine.update_settings({'source': 'demo'})
        engine.close()
        for operation in (engine.start, engine.request_check, engine.check):
            with self.assertRaises(RuntimeError):
                operation()


if __name__ == '__main__':
    unittest.main()
