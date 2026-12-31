import os
import smtplib
import unittest
from unittest.mock import MagicMock, patch

from grade_watch.config import DEFAULTS, Settings
from grade_watch.setup import FormError, preview, probe, send_test_mail
from tests._support import remove_root, temp_root

CAU = {'username': '20240001', 'password': 'secret', 'route': 'auto'}
MAIL = {'mail_enabled': True, 'smtp_host': 'smtp.example.invalid', 'smtp_port': 465,
        'smtp_username': 'from@example.invalid', 'smtp_password': 'mail-secret',
        'mail_to': 'me@example.invalid'}


class FakeEngine:
    def __init__(self, rows=None, error=None):
        self.rows = rows
        self.error = error
        self.seen = None

    def fetch(self, cfg):
        self.seen = cfg
        if self.error:
            raise self.error
        return self.rows


class SetupTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {k: '' for k in os.environ if k.startswith('GRADE_WATCH_')})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = temp_root('setup-')
        self.addCleanup(remove_root, self.root)
        self.settings = Settings(self.root)

    def test_preview_diagnoses_fields_without_echoing_secrets(self):
        cases = [
            ({'interval_seconds': 5}, 'interval_seconds'),
            ({'route': 'bogus'}, 'route'),
            ({'smtp_port': 0}, 'smtp_port'),
            ({'proxy': 'http://user:pass@127.0.0.1:1080'}, 'proxy'),
            ({'unexpected': 'x'}, 'route'),
            ({'password': 'only-password'}, 'username'),
            ({'username': 'only-user'}, 'password'),
        ]
        for payload, field in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(FormError) as caught:
                    preview(self.settings, payload)
                self.assertEqual(caught.exception.field, field)
                self.assertNotIn('only-password', str(caught.exception))

    def test_preview_requires_mail_fields_when_enabled(self):
        for missing in ('smtp_host', 'smtp_username', 'mail_to'):
            payload = {**MAIL}
            payload[missing] = ''
            with self.subTest(missing=missing):
                with self.assertRaises(FormError) as caught:
                    preview(self.settings, payload)
                self.assertEqual(caught.exception.field, missing)
        with self.assertRaises(FormError) as caught:
            preview(self.settings, {**MAIL, 'mail_to': 'a@example.invalid,b@example.invalid'})
        self.assertEqual(caught.exception.field, 'mail_to')

    def test_preview_saves_nothing_and_rejects_bad_bearer(self):
        cfg = preview(self.settings, {**CAU, 'route': 'cas'})
        self.assertEqual(cfg['route'], 'cas')
        self.assertFalse((self.root / 'data' / 'config.json').exists())
        with self.assertRaises(FormError) as caught:
            preview(self.settings, {'username': '\ud800'})
        self.assertEqual(caught.exception.field, 'username')

    def test_probe_reports_count_and_never_enables_mail(self):
        rows = [{'term': 'T', 'code': 'A1', 'name': '代数', 'score': '90', 'credits': '3',
                 'usual': '', 'final': '', 'status': '无明细'},
                {'term': 'T', 'code': 'A2', 'name': '几何', 'score': '85', 'credits': '2',
                 'usual': '', 'final': '', 'status': '无明细'}]
        engine = FakeEngine(rows)
        result = probe(engine, {**CAU, **MAIL})
        self.assertEqual(result['count'], 2)
        self.assertEqual(len(result['grades']), 2)
        self.assertFalse(engine.seen['mail_enabled'])
        self.assertEqual(engine.seen['smtp_password'], '')

    def test_probe_missing_config_and_error_mapping(self):
        with self.assertRaises(FormError) as caught:
            probe(FakeEngine([]), {**DEFAULTS})
        self.assertEqual(caught.exception.field, 'username')
        mappings = [
            (FakeEngine(error=RuntimeError('proxy connect failed')), 'socks5h://127.0.0.1:1080', 'proxy'),
            (FakeEngine(error=RuntimeError('网络连接失败')), '', 'route'),
            (FakeEngine(error=RuntimeError('账号或密码错误')), '', 'password'),
        ]
        for engine, proxy, field in mappings:
            with self.subTest(field=field):
                with self.assertRaises(FormError) as caught:
                    probe(engine, {**CAU, 'proxy': proxy})
                self.assertEqual(caught.exception.field, field)
        with self.assertRaises(FormError) as caught:
            probe(FakeEngine(error=RuntimeError('其他错误')), CAU)
        self.assertEqual(caught.exception.field, 'route')

    def test_probe_rejects_empty_or_partial_rows(self):
        with self.assertRaises(FormError):
            probe(FakeEngine([]), CAU)
        with self.assertRaises(FormError):
            probe(FakeEngine([{'name': '代数', 'score': ''}]), CAU)

    def test_send_test_mail_sends_fixed_message_on_ssl(self):
        smtp = MagicMock()
        with patch('grade_watch.setup.smtplib.SMTP_SSL', return_value=smtp) as ssl_ctor:
            result = send_test_mail({**DEFAULTS, **MAIL})
        self.assertEqual(result, {'sent': True})
        ssl_ctor.assert_called_once()
        args, kwargs = ssl_ctor.call_args
        self.assertEqual(args[:2], ('smtp.example.invalid', 465))
        smtp.login.assert_called_once_with('from@example.invalid', 'mail-secret')
        smtp.send_message.assert_called_once()
        msg = smtp.send_message.call_args.args[0]
        self.assertEqual(msg['To'], 'me@example.invalid')
        self.assertIn('邮件测试', msg['Subject'])

    def test_send_test_mail_requires_enabled_and_password(self):
        with self.assertRaises(FormError) as caught:
            send_test_mail({**DEFAULTS})
        self.assertEqual(caught.exception.field, 'mail_enabled')
        with self.assertRaises(FormError) as caught:
            send_test_mail({**DEFAULTS, **MAIL, 'smtp_password': ''})
        self.assertEqual(caught.exception.field, 'smtp_password')

    def test_send_test_mail_maps_smtp_errors(self):
        cases = [
            (smtplib.SMTPAuthenticationError(535, b'no'), 'smtp_password'),
            (smtplib.SMTPRecipientsRefused({}), 'mail_to'),
            (smtplib.SMTPSenderRefused(550, b'no', 'x'), 'smtp_username'),
            (OSError('dns'), 'smtp_host'),
        ]
        for exc, field in cases:
            with self.subTest(field=field):
                smtp = MagicMock()
                if field == 'mail_to':
                    smtp.send_message.side_effect = exc
                elif field == 'smtp_host':
                    smtp.__enter__.side_effect = exc
                else:
                    smtp.login.side_effect = exc
                with patch('grade_watch.setup.smtplib.SMTP_SSL', return_value=smtp):
                    with self.assertRaises(FormError) as caught:
                        send_test_mail({**DEFAULTS, **MAIL})
                self.assertEqual(caught.exception.field, field)

    def test_send_test_mail_starttls_for_non_465(self):
        smtp = MagicMock()
        with patch('grade_watch.setup.smtplib.SMTP', return_value=smtp) as plain:
            result = send_test_mail({**DEFAULTS, **MAIL, 'smtp_port': 587})
        self.assertEqual(result, {'sent': True})
        plain.assert_called_once()
        self.assertEqual(smtp.ehlo.call_count, 2)
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once()


if __name__ == '__main__':
    unittest.main()
