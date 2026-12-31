import json
import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from grade_watch.config import DEFAULTS, Settings, validate

REPO_ROOT = Path(__file__).resolve().parents[1]
WORK_ROOT = REPO_ROOT / '.test-work'
MAIL = dict(mail_enabled=True, smtp_host='smtp.example.invalid', smtp_username='sender@example.invalid',
            smtp_password='mail-secret', mail_to='receiver@example.invalid')
CAU = dict(username='20240001', password='school-secret', route='auto')


class OfflineCase(unittest.TestCase):
    def setUp(self):
        WORK_ROOT.mkdir(exist_ok=True)
        self.root = WORK_ROOT / uuid4().hex
        # Inherit workspace ACL instead of creating a private 0700 DACL on Windows.
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith('GRADE_WATCH_')}
        self.enterContext(patch.dict(os.environ, env, clear=True))


class ValidateTests(OfflineCase):
    def test_defaults_are_empty_and_single_person_only(self):
        cfg = validate({})
        self.assertEqual(cfg, DEFAULTS)
        self.assertEqual((cfg['username'], cfg['password'], cfg['mail_to']), ('', '', ''))
        for bad in ({'accounts': []}, {'account': 'other'}, {'source': 'demo'}, {'source': 'csv'},
                    {'login_url': 'https://x.invalid'}, {'csv_path': 'x.csv'}):
            with self.assertRaises(ValueError):
                validate(bad)

    def test_rejects_invalid_fields(self):
        invalid = [
            None, [], {'username': 'line\nbreak'}, {'username': 'a' * 65}, {'password': 'a\x00b'},
            {'route': 'session'}, {'mail_enabled': 1}, {'auto_start': 'yes'},
            {'interval_seconds': 59}, {'interval_seconds': 86401}, {'interval_seconds': True},
            {'confirm_rounds': 0}, {'confirm_rounds': 11}, {'confirm_rounds': True},
            {'smtp_port': 0}, {'smtp_port': 65536}, {'smtp_port': False},
            {'proxy': 'socks5h://example.invalid'}, {'proxy': 'http://x.invalid:bad'},
            {'proxy': 'http://user:pass@example.invalid:8080'}, {'proxy': 'socks4://1.2.3.4:1080'},
            {'mail_enabled': True}, {**MAIL, 'mail_to': ''},
            {**MAIL, 'mail_to': 'one@example.invalid,two@example.invalid'},
            {**MAIL, 'mail_to': 'bad'},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    validate(payload)

    def test_accepts_cau_and_mail(self):
        cfg = validate({**CAU, **MAIL, 'proxy': 'socks5h://127.0.0.1:1080', 'interval_seconds': 900,
                        'confirm_rounds': 3, 'auto_start': True})
        self.assertEqual(cfg['route'], 'auto')
        self.assertEqual(cfg['mail_to'], 'receiver@example.invalid')


class SettingsTests(OfflineCase):
    def test_preview_read_only_and_secret_scope(self):
        settings = Settings(self.root)
        with patch('grade_watch.config.atomic_json') as write:
            preview = settings.preview({**CAU, **MAIL})
            write.assert_not_called()
        self.assertFalse(settings.path.exists())
        self.assertEqual(preview['password'], 'school-secret')
        self.assertEqual(preview['smtp_password'], 'mail-secret')
        settings.update({**CAU, **MAIL})
        self.assertEqual(preview, settings.effective())
        saved = settings.path.read_bytes()
        # Empty password keeps the stored one; changing account scope requires re-entry.
        self.assertEqual(settings.preview({'password': ''}), preview)
        for bad in ({'username': '20240002'}, {'route': 'direct'}, {'smtp_host': 'other.invalid'}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    settings.preview(bad)
        self.assertEqual(settings.preview({**CAU, 'password': 'new-secret'})['password'], 'new-secret')
        self.assertEqual(settings.preview({'route': 'direct', 'password': 'new-secret'})['route'], 'direct')
        self.assertEqual(settings.preview({'clear_password': True, 'username': '', 'password': ''})['password'], '')
        self.assertEqual(settings.effective(), preview)
        self.assertEqual(settings.path.read_bytes(), saved)

    def test_preview_requires_username_and_password_as_pair(self):
        settings = Settings(self.root)
        for bad in ({'password': 'x'}, {'username': 'x'}):
            with self.assertRaises(ValueError) as caught:
                settings.preview(bad)
            self.assertIn('同时填写', str(caught.exception))

    def test_public_masks_secrets_and_env_overrides(self):
        Settings(self.root).update({**CAU, **MAIL})
        env = {'GRADE_WATCH_PASSWORD': 'env-secret',
               'GRADE_WATCH_PASSWORD_SCOPE': '20240001 auto'}
        with patch.dict(os.environ, env):
            settings = Settings(self.root)
            public = settings.public()
            self.assertTrue(public['password_from_env'])
            self.assertEqual(public['password'], '')
            self.assertEqual(public['has_password'], True)
            self.assertEqual(settings.effective()['password'], 'env-secret')
            self.assertEqual(settings.effective()['smtp_password'], 'mail-secret')
            self.assertTrue(settings.path.read_text('utf-8').find('env-secret') < 0)
        with patch.dict(os.environ, {'GRADE_WATCH_PASSWORD': 'env-secret'}):
            fresh = Settings(self.root)
            public = fresh.public()
            self.assertTrue(public['password_from_env'])
            self.assertEqual(fresh.effective()['password'], 'env-secret')
            self.assertTrue(fresh.preview({'password': ''})['password'] == 'env-secret')

    def test_clear_removes_saved_password(self):
        settings = Settings(self.root)
        settings.update(CAU)
        cleared = settings.update({'clear_password': True, 'username': '', 'password': ''})
        self.assertFalse(cleared['has_password'])
        self.assertEqual(settings.effective()['password'], '')
        self.assertEqual(settings.preview({'clear_password': True})['password'], '')
        # A cleared password never silently reuses an environment credential in the preview.
        with patch.dict(os.environ, {'GRADE_WATCH_PASSWORD': 'env-secret'}):
            fresh = Settings(self.root)
            self.assertEqual(fresh.preview({'clear_password': True})['password'], '')

    def test_unknown_or_non_object_settings_rejected(self):
        settings = Settings(self.root)
        for bad in (None, [], {'source': 'demo'}, {'accounts': [CAU]}, {'interval_seconds': '900'}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    settings.update(bad)

    def test_atomic_persist_writes_json(self):
        Settings(self.root).update({**CAU, **MAIL, 'interval_seconds': 600})
        data = json.loads((self.root / 'data' / 'config.json').read_text('utf-8'))
        self.assertEqual(data['username'], '20240001')
        self.assertEqual(data['interval_seconds'], 600)
        self.assertEqual(data['smtp_password'], 'mail-secret')
        self.assertFalse(list((self.root / 'data').glob('*.tmp')))


if __name__ == '__main__':
    unittest.main()
