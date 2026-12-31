"""仅模拟 HTTPSHandler 的最终收发；保留 urllib 的请求、Cookie 和状态处理。"""
from email.message import Message
from io import BytesIO
import ssl
import sys
import unittest
from unittest.mock import patch
from urllib import request
from urllib.parse import parse_qs

from grade_watch.adapters import fetch
from grade_watch.adapters import _builtin, jw_client
from tests.test_adapters import _CAS, _CAS_FORM, _EXPECTED, _GRADE, _GRADE_ORIGIN, _LOGIN, _ROW, _SERVICE, _html


class Response(BytesIO):
    def __init__(self, body=b'', status=200, **headers):
        super().__init__(body.encode() if isinstance(body, str) else body)
        self.status = self.code = status
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key.replace('_', '-')] = value

    def info(self):
        return self.headers


class BuiltinTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(sys.modules, {'bs4': None, 'curl_cffi': None, 'curl_cffi.requests': None}).start()
        self.send = patch.object(request.HTTPSHandler, 'https_open', autospec=True).start()
        self.system_proxy = patch.object(request, 'getproxies', side_effect=AssertionError).start()
        self.bypass = patch.object(request, 'proxy_bypass', side_effect=AssertionError).start()
        self.config = dict(source='http', grade_url=_GRADE, login_url=_LOGIN, route='session',
                           username='用户', password='mock', _session_cookie='sid=session',
                           _session_origin=_GRADE_ORIGIN)

    def test_session_tls_timeout_encoding_and_no_system_proxy(self):
        html = _html(_ROW).replace('测试课', '测试<span>课</span>&nbsp;')
        for charset in ('gb2312', 'gb18030', 'utf-8'):
            self.send.return_value = Response(html.encode(charset), Content_Type='text/html; charset=' + charset)
            self.assertEqual(fetch(self.config), _EXPECTED)
            handler, req = self.send.call_args.args
            self.assertTrue(handler._context.check_hostname)
            self.assertEqual(handler._context.verify_mode, ssl.CERT_REQUIRED)
            self.assertEqual(req.timeout, 20)
            self.assertEqual(req.get_header('Cookie'), 'sid=session')
            self.assertEqual(req.host, 'grades.example.test')
        self.system_proxy.assert_not_called()
        self.bypass.assert_not_called()

    def test_proxy_tunnel_and_explicit_rejection(self):
        self.config['proxy'] = 'http://proxy.test:8080'
        self.send.return_value = Response(_html(_ROW).encode('gbk'))
        self.assertEqual(fetch(self.config), _EXPECTED)
        req = self.send.call_args.args[1]
        self.assertEqual((req.host, req._tunnel_host), ('proxy.test:8080', 'grades.example.test'))
        self.assertEqual(req.get_header('Host'), 'grades.example.test')
        self.bypass.assert_not_called()
        for scheme in ('https', 'socks5', 'socks5h'):
            self.config['proxy'] = scheme + '://proxy.test:8080'
            with self.assertRaisesRegex(ValueError, '仅支持 HTTP 代理'):
                fetch(self.config)
        self.assertEqual(self.send.call_count, 1)

    def test_cas_cookie_jars_and_form(self):
        self.config.update(route='cas', cas_url=_CAS, login_url=_SERVICE)
        self.send.side_effect = [
            Response(_CAS_FORM, Set_Cookie='id=cas; Domain=.example.test; Path=/; Secure'),
            Response(status=302, Location=_SERVICE + '?ticket=fixture'),
            Response(Set_Cookie='id=grade; Path=/; Secure'), Response(_html(_ROW))]
        self.assertEqual(fetch(self.config), _EXPECTED)
        requests = [call.args[1] for call in self.send.call_args_list]
        self.assertEqual([r.get_header('Cookie') for r in requests], [None, 'id=cas', None, 'id=grade'])
        self.assertEqual(parse_qs(requests[1].data.decode()), {
            'username': ['用户'], 'password': ['mock'], 'execution': ['e3s2'], '_eventId': ['submit']})

    def test_no_post_on_challenge_or_untrusted_form(self):
        self.config.update(route='cas', cas_url=_CAS, login_url=_SERVICE)
        for form in (_CAS_FORM + '<input aria-label="验证码">', _CAS_FORM + '<input name="totp">',
                     _CAS_FORM.replace('/cas/submit', '//evil.test/'), _CAS_FORM + '<input id="lt">',
                     _CAS_FORM.replace('</form>', '<script></script></form>')):
            self.send.reset_mock()
            self.send.return_value = Response(form)
            with self.assertRaises(RuntimeError):
                fetch(self.config)
            self.send.assert_called_once()
            self.assertEqual(self.send.call_args.args[1].get_method(), 'GET')

    def test_direct_cookie_on_manual_redirect(self):
        self.config.update(route='direct', proxy='http://proxy.test:8080')
        self.send.side_effect = [Response(status=302, Location='/home', Set_Cookie='sid=direct; Path=/; Secure'),
                                 Response(), Response(_html(_ROW))]
        self.assertEqual(fetch(self.config), _EXPECTED)
        requests = [call.args[1] for call in self.send.call_args_list]
        self.assertEqual([r.get_method() for r in requests], ['POST', 'GET', 'GET'])
        self.assertEqual([r.get_header('Cookie') for r in requests], [None, 'sid=direct', 'sid=direct'])

    def test_never_auto_redirect_or_repost(self):
        for route, status, dest in [('session', 302, '//evil.test/'), ('direct', 307, '/again')]:
            self.config['route'] = route
            self.send.reset_mock()
            self.send.return_value = Response(status=status, Location=dest)
            with self.assertRaises(RuntimeError):
                fetch(self.config)
            self.send.assert_called_once()

    def test_download_limit_and_truncation(self):
        with patch.object(_builtin, '_MAX_BYTES', 32):
            for response in (Response(b'x' * 33), Response(Content_Length='33'), Response(b'x', Content_Length='2')):
                self.send.return_value = response
                with self.assertRaisesRegex(ValueError, '下载'):
                    fetch(self.config)
                self.assertTrue(response.closed)

    def test_reject_expired_login_duplicate_and_partial_table(self):
        with self.assertRaises(RuntimeError):
            jw_client.parse_grades('<input type="password">' + _html(_ROW))
        for html in (_html(_ROW, _ROW), _html(_ROW) * 2, _html(_ROW, '<tr><td>残缺</td></tr>')):
            with self.assertRaises(ValueError):
                jw_client.parse_grades(html)
