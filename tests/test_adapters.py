import os
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from grade_watch.adapters import fetch
from grade_watch.adapters.jw_client import parse_grades

_GRADE_ORIGIN = "https://grades.example.test"
_GRADE = _GRADE_ORIGIN + "/results"
_LOGIN = "https://grades.example.test/sign-in"
_CAS = "https://identity.example.test/cas"
_SERVICE = "https://grades.example.test/return"
_HEAD = "<tr><th>课程名称</th><th>学分</th><th>成绩</th><th>开课学期</th><th>课程编号</th><th>备注</th></tr>"
_ROW = "<tr><td>测试课</td><td>2.5</td><td><a href='/ignored-detail'>A-</a></td><td>2030-1</td><td>TEST01</td><td>不应输出</td></tr>"
_EXPECTED = [{"term": "2030-1", "code": "TEST01", "name": "测试课", "score": "A-", "credits": "2.5"}]
_CAS_FORM = """<form METHOD='POST' action='/cas/submit'>
    <input type='text' name='username'>
    <input type='password' name='password'>
    <input value='e3s2' name='execution' type='hidden'>
    <input name='other' value='not-sent'>
</form>"""


def _html(*rows):
    return '<table id="dataList">' + _HEAD + "".join(rows) + "</table>"


def _response(status, text="", location=""):
    return SimpleNamespace(status_code=status, text=text, headers={"location": location})


class _FakeHTTP:
    """每一步只使用内置响应；记录 Session 边界及请求参数。"""

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []
        self.proxies = []

    def open(self, proxy):
        index = len(self.proxies)
        self.proxies.append(proxy)
        return nullcontext(SimpleNamespace(request=lambda *args, **kwargs: self.request(index, *args, **kwargs)))

    def request(self, session, method, url, **kwargs):
        self.requests.append((session, method, url, kwargs))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


class GradesTests(unittest.TestCase):
    def test_table_uses_headers_and_ignores_links_and_unneeded_columns(self):
        self.assertEqual(parse_grades(_html(_ROW)), _EXPECTED)

    def test_empty_duplicate_and_missing_header_are_rejected(self):
        for html in (_html(), _html('<tr><td colspan="6">暂无成绩</td></tr>'),
                     _html(_ROW, _ROW), _html(_ROW).replace("<th>学分</th>", "<th>未知</th>")):
            with self.subTest(html=html), self.assertRaises(ValueError):
                parse_grades(html)

    def test_bad_row_never_becomes_partial_snapshot(self):
        with self.assertRaises(ValueError):
            parse_grades(_html(_ROW, "<tr><td>不完整</td></tr>"))


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(source="http", grade_url=_GRADE, login_url=_LOGIN,
                           username="mock-user", password="mock-password", route="direct")
        # 测试中即使漏掉某处 mock，也不会构造真正的 Session。
        self.addCleanup(patch.stopall)
        patch("grade_watch.adapters.jw_client._session", side_effect=AssertionError("missing HTTP mock")).start()

    def _session_config(self, **overrides):
        self.config.update(dict(route="session", _session_cookie="TOKEN=fixture", _session_origin=_GRADE_ORIGIN),
                           **overrides)

    def _mock(self, *responses):
        http = _FakeHTTP(*responses)
        patch("grade_watch.adapters.jw_client._session", side_effect=http.open).start()
        return http

    def test_direct_login_then_grades(self):
        self.config["proxy"] = "socks5h://127.0.0.1:1080"
        http = self._mock(_response(302, location="/home"), _response(200), _response(200, _html(_ROW)))
        self.assertEqual(fetch(self.config), _EXPECTED)
        self.assertEqual([(i, method, url) for i, method, url, _ in http.requests], [
            (0, "POST", _LOGIN), (0, "GET", "https://grades.example.test/home"), (0, "GET", _GRADE),
        ])
        self.assertEqual(http.proxies, [self.config["proxy"]])
        self.assertEqual(http.requests[0][3]["data"]["encoded"], "bW9jay11c2Vy%%%bW9jay1wYXNzd29yZA==")
        self.assertTrue(all(kwargs["allow_redirects"] is False for _, _, _, kwargs in http.requests))
        self.assertTrue(all("data" not in kwargs for _, _, _, kwargs in http.requests[1:]))

    def test_never_follow_untrusted_or_reposting_redirect(self):
        for status, destination in (
            (302, "//others.example.test/handoff"),
            (302, "https://grades.example.test:444/handoff"),
            (302, "https://grades.example.test@other.example.test/handoff"),
            (302, "http://other.example.test/handoff"),
            (302, "http://grades.example.test:444/handoff"),
            (307, "https://grades.example.test/hand-off"),
        ):
            with self.subTest(destination=destination, status=status):
                http = self._mock(_response(status, location=destination))
                with self.assertRaises(RuntimeError):
                    fetch(self.config)
                self.assertEqual(len(http.requests), 1)

    def test_standard_cas_uses_only_configured_origins_with_separate_cookie_jars(self):
        self.config.update(route="cas", cas_url=_CAS, login_url=_SERVICE)
        http = self._mock(_response(200, _CAS_FORM), _response(302, location=_SERVICE + "?ticket=fake-ticket"),
                          _response(200), _response(200, _html(_ROW)))
        self.assertEqual(fetch(self.config), _EXPECTED)
        first, post, service, grade = http.requests
        self.assertEqual(parse_qs(urlsplit(first[2]).query), {"service": [_SERVICE]})
        self.assertEqual(post[:3], (0, "POST", "https://identity.example.test/cas/submit"))
        self.assertEqual(post[3]["data"], {
            "username": "mock-user", "password": "mock-password",
            "execution": "e3s2", "_eventId": "submit",
        })
        self.assertEqual(service[:3], (1, "GET", _SERVICE + "?ticket=fake-ticket"))
        self.assertEqual(grade[:3], (1, "GET", _GRADE))

    def test_direct_and_followup_redirects_upgrade_only_configured_https_origins(self):
        for location in ("http://grades.example.test/home", "http://grades.example.test:80/home"):
            with self.subTest(location=location):
                http = self._mock(_response(302, location=location),
                                  _response(302, location="http://grades.example.test/ready"),
                                  _response(200), _response(200, _html(_ROW)))
                self.assertEqual(fetch(self.config), _EXPECTED)
                self.assertTrue(all(url.startswith("https://") for _, _, url, _ in http.requests))
                self.assertEqual([method for _, method, _, _ in http.requests], ["POST", "GET", "GET", "GET"])
                self.assertTrue(all("data" not in kwargs for _, _, _, kwargs in http.requests[1:]))

    def test_followup_get_does_not_upgrade_unconfigured_domain_or_port(self):
        self._session_config()
        for target in ("http://other.example.test/results", "http://grades.example.test:8080/results"):
            with self.subTest(target=target):
                http = self._mock(_response(302, location=target))
                with self.assertRaises(RuntimeError):
                    fetch(self.config)
                self.assertEqual(len(http.requests), 1)

    def test_cas_rejects_custom_rsa_lt_scripts_and_visible_captcha_before_post(self):
        self.config.update(route="cas", cas_url=_CAS, login_url=_SERVICE)
        for extra in ("<input name='lt' type='hidden' value='challenge'>", "<input name='rsa'>",
                      "<input name='captcha' type='text'>", "<script>customLogin()</script>"):
            with self.subTest(extra=extra):
                http = self._mock(_response(200, _CAS_FORM.replace("</form>", extra + "</form>")))
                with self.assertRaises(RuntimeError):
                    fetch(self.config)
                self.assertEqual(len(http.requests), 1)
                self.assertEqual(http.requests[0][1], "GET")

    def test_cas_legacy_service_is_not_requested_over_plain_http(self):
        self.config.update(route="cas", cas_url=_CAS + "?service=http%3A%2F%2Fgrades.example.test%2Freturn",
                           login_url="")
        http = self._mock(_response(200, _CAS_FORM),
                          _response(302, location="http://grades.example.test/return?ticket=fake-ticket"),
                          _response(200), _response(200, _html(_ROW)))
        self.assertEqual(fetch(self.config), _EXPECTED)
        self.assertEqual(parse_qs(urlsplit(http.requests[0][2]).query), {"service": ["http://grades.example.test/return"]})
        self.assertEqual(http.requests[2][2], _SERVICE + "?ticket=fake-ticket")

    def test_cas_never_posts_credentials_to_grade_origin_or_other_origin(self):
        self.config.update(route="cas", cas_url=_CAS, login_url=_SERVICE)
        for action in (_SERVICE, "https://other.example.test/post"):
            with self.subTest(action=action):
                http = self._mock(_response(200, _CAS_FORM.replace("/cas/submit", action)))
                with self.assertRaises(RuntimeError):
                    fetch(self.config)
                self.assertEqual(len(http.requests), 1)

    def test_cas_rejects_unconfigured_service_before_network(self):
        self.config.update(route="cas", cas_url=_CAS + "?service=https://other.example.test/callback", login_url="")
        http = self._mock()
        with self.assertRaises(ValueError):
            fetch(self.config)
        self.assertEqual(http.requests, [])

    def test_cas_rejects_configured_callback_on_different_host_or_port_before_network(self):
        http = self._mock()
        for callback in ("https://other.example.test/return", "https://grades.example.test:8443/return"):
            for cas_url in (_CAS, _CAS + "?service=" + callback):
                with self.subTest(callback=callback, cas_url=cas_url):
                    self.config.update(route="cas", cas_url=cas_url, login_url=callback)
                    with self.assertRaisesRegex(ValueError, "login_url.*grade_url.*同一 HTTPS 来源"):
                        fetch(self.config)
        self.assertEqual(http.requests, [])

    def test_cas_rejects_returned_ticket_on_different_origin(self):
        self.config.update(route="cas", cas_url=_CAS, login_url=_SERVICE)
        http = self._mock(_response(200, _CAS_FORM),
                          _response(302, location="https://other.example.test/return?ticket=fake-ticket"))
        with self.assertRaisesRegex(RuntimeError, "服务回调.*同一 HTTPS 来源") as error:
            fetch(self.config)
        self.assertNotIn("fake-ticket", str(error.exception))
        self.assertEqual([request[1] for request in http.requests], ["GET", "POST"])

    def test_session_cookie_only_reaches_its_bound_origin(self):
        self._session_config(cookie="ignored", login_url="https://identity.example.test/sign-in",
                             _session_origin="https://GRADES.example.test:443/")
        http = self._mock(_response(302, location="/latest"), _response(200, _html(_ROW)))
        self.assertEqual(fetch(self.config), _EXPECTED)
        self.assertEqual([r[3]["headers"] for r in http.requests], [{"Cookie": "TOKEN=fixture"}] * 2)
        http = self._mock(_response(302, location=self.config["login_url"]))
        with self.assertRaises(RuntimeError) as error:
            fetch(self.config)
        self.assertNotIn("TOKEN=fixture", str(error.exception))
        self.assertEqual(len(http.requests), 1)

    def test_adapter_does_not_read_session_cookie_or_origin_from_environment(self):
        http = self._mock()
        self.config.update(route="session", cookie="ignored")
        with patch.dict(os.environ, {"GRADE_WATCH_COOKIE": "TOKEN=fixture", "GRADE_WATCH_COOKIE_ORIGIN": _GRADE_ORIGIN}):
            with self.assertRaisesRegex(ValueError, "GRADE_WATCH_COOKIE"):
                fetch(self.config)
            self.config["_session_cookie"] = "TOKEN=fixture"
            with self.assertRaisesRegex(ValueError, "GRADE_WATCH_COOKIE_ORIGIN"):
                fetch(self.config)
        self.assertEqual(http.requests, [])

    def test_session_rejects_missing_or_unsafe_cookie(self):
        http = self._mock()
        for cookie in (None, "", "\nnot-a-header"):
            with self.subTest(cookie=cookie):
                self._session_config(_session_cookie=cookie)
                with self.assertRaisesRegex(ValueError, "GRADE_WATCH_COOKIE"):
                    fetch(self.config)
        self.assertEqual(http.requests, [])

    def test_session_origin_must_be_explicit_and_match_grade_url(self):
        http = self._mock()
        for origin in (None, "http://grades.example.test", _GRADE, _GRADE_ORIGIN + "?",
                       _GRADE_ORIGIN + "#", "https://grades.example.test:8443", "https://other.example.test"):
            with self.subTest(origin=origin):
                self._session_config(_session_origin=origin)
                with self.assertRaisesRegex(ValueError, "GRADE_WATCH_COOKIE_ORIGIN") as error:
                    fetch(self.config)
                self.assertNotIn("TOKEN=fixture", str(error.exception))
        self._session_config(grade_url="https://other.example.test/results")
        with self.assertRaisesRegex(ValueError, "来源不一致"):
            fetch(self.config)
        self.assertEqual(http.requests, [])

    def test_remote_body_and_low_level_exception_are_not_reported(self):
        for response in (_response(200, "mock-password private-body"), OSError("mock-password private-url")):
            with self.subTest(response=response):
                self._mock(response)
                with self.assertRaises(RuntimeError) as error:
                    fetch(self.config)
                self.assertNotIn("mock-password", str(error.exception))
                self.assertNotIn("private-", str(error.exception))

    def test_expired_session_does_not_interpret_login_page_as_empty_grades(self):
        self._session_config()
        self._mock(_response(200, '<form><input type="password"></form>'))
        with self.assertRaisesRegex(RuntimeError, "成绩页要求登录"):
            fetch(self.config)

    def test_session_redirect_loop_is_bounded(self):
        self._session_config()
        http = self._mock(*(_response(302, location="/results") for _ in range(30)))
        with self.assertRaisesRegex(RuntimeError, "跳转次数过多"):
            fetch(self.config)
        self.assertLess(len(http.requests), 30)

    def test_proxy_url_is_validated_without_exposing_credentials(self):
        self.config["proxy"] = "http://mock-user:mock-password@proxy.example.test:8080"
        http = self._mock()
        with self.assertRaises(ValueError) as error:
            fetch(self.config)
        self.assertEqual(http.requests, [])
        self.assertNotIn("mock-password", str(error.exception))

    def test_config_defaults_to_no_http_destination(self):
        http = self._mock()
        self.config["grade_url"] = ""
        with self.assertRaisesRegex(ValueError, "grade_url"):
            fetch(self.config)
        self.assertEqual(http.requests, [])


if __name__ == "__main__":
    unittest.main()
