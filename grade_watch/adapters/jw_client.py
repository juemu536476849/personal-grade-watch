"""单人教务总成绩列表适配器。

兼容常见教务直登表单及总成绩表头。无预设站点或路径，不下载明细或附件。
"""
from __future__ import annotations

import base64
from contextlib import ExitStack
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from ._builtin import BuiltinError, BuiltinSession, parse_html

_REDIRECTS = {301, 302, 303, 307, 308}
_COLUMNS = {
    "term": {"开课学期", "学年学期", "学期", "term"},
    "code": {"课程编号", "课程代码", "课程号", "code"},
    "name": {"课程名称", "课程名", "name"},
    "score": {"总评成绩", "总成绩", "总评", "成绩", "score"},
    "credits": {"学分", "credits"},
}


def _soup(html: str):
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return parse_html(html)

    return BeautifulSoup(html, "html.parser")


def parse_grades(html: str) -> list[dict[str, str]]:
    """只按明确的表头提取五列；不返回身份字段、链接或其他页面数据。"""
    soup = _soup(html)
    if "请先登录" in soup.get_text() or soup.find("input", attrs={"type": "password"}):
        raise RuntimeError("成绩页要求登录，请检查认证配置或更新会话")
    def text(cell):
        return cell.get_text().replace("\xa0", " ").strip()

    matches = []
    tables = soup.find_all("table", id="dataList") or soup.find_all("table")
    for table in tables:
        rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
        if not rows:
            continue
        heads = [text(cell).lower() for cell in rows[0].find_all(("th", "td"), recursive=False)]
        indices = {key: [i for i, head in enumerate(heads) if head in aliases]
                   for key, aliases in _COLUMNS.items()}
        if all(len(values) == 1 for values in indices.values()):
            matches.append((rows[1:], {key: values[0] for key, values in indices.items()}, len(heads)))

    if len(matches) != 1:
        raise ValueError("未找到唯一可识别的总成绩表，请检查成绩页地址或表头格式")
    rows, columns, width = matches[0]
    result = []
    keys = set()
    for row in rows:
        cells = row.find_all(("td", "th"), recursive=False)
        values = [text(cell) for cell in cells]
        if not any(values):
            continue
        if len(cells) == 1 and cells[0].get("colspan") == str(width):
            if not result and values[0].rstrip("。！! ") in {"暂无数据", "暂无成绩", "没有查询到数据", "没有查询到记录", "无数据"}:
                continue
        if len(cells) != width or any(
            cell.get("rowspan", "1") != "1" or cell.get("colspan", "1") != "1" for cell in cells
        ):
            raise ValueError("总成绩表中存在无法识别的行，已拒绝本次结果")
        grade = {key: values[index] for key, index in columns.items()}
        if not all(grade[field] for field in ("term", "name", "score", "credits")):
            raise ValueError("总成绩表中存在缺失必要字段的行，已拒绝本次结果")
        key = (grade["term"], grade["code"], grade["name"])
        if key in keys:
            raise ValueError("总成绩表含重复的学期、课程编号与课程名称组合")
        keys.add(key)
        result.append(grade)
    if not result:
        raise ValueError("总成绩表为空，已拒绝本次结果")
    return result


def _origin(url: str, *, allow_http: bool = False) -> tuple[str, str, int]:
    """拒绝可导致 Python 与 HTTP 客户端对目的地理解不一致的 URL。"""
    if not isinstance(url, str) or not url or any(
        ord(c) < 33 or ord(c) > 126 or c == "\\" for c in url
    ):
        raise ValueError("地址必须是有效的 HTTPS URL")
    try:
        parts = urlsplit(url)
        schemes = {"https", "http"} if allow_http else {"https"}
        host = parts.hostname
        if (parts.scheme not in schemes or not host or parts.username is not None
                or parts.password is not None or "%" in parts.netloc or "#" in url):
            raise ValueError
        port = parts.port
        if port == 0:
            raise ValueError
        return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise ValueError("地址必须是有效的 HTTPS URL，且不能包含账号密码或片段") from None


def _configured_url(config: dict, key: str) -> str:
    url = config.get(key)
    try:
        _origin(url)
    except ValueError:
        raise ValueError(f"请将 {key} 配置为有效的 HTTPS URL（不含账号密码或片段）") from None
    return url


def _bound_cookie(config: dict, grade_origin: tuple) -> str:
    cookie = config.get("_session_cookie")
    if not isinstance(cookie, str) or not cookie.strip() or any(ord(c) < 32 or ord(c) > 126 for c in cookie):
        raise ValueError("请在本机环境变量 GRADE_WATCH_COOKIE 中提供有效的会话 Cookie")
    expected = config.get("_session_origin")
    try:
        origin = _origin(expected)
        if urlsplit(expected).path not in {"", "/"} or "?" in expected:
            raise ValueError
    except ValueError:
        raise ValueError("请将 GRADE_WATCH_COOKIE_ORIGIN 设为会话 Cookie 所属的 HTTPS 来源（仅主机和可选端口）") from None
    if origin != grade_origin:
        raise ValueError("GRADE_WATCH_COOKIE_ORIGIN 与 grade_url 的 HTTPS 来源不一致，未使用会话 Cookie")
    return cookie


def _target(url: str, location: str) -> str:
    if not isinstance(location, str) or not location or any(
        ord(c) < 33 or ord(c) > 126 or c == "\\" for c in location
    ):
        raise RuntimeError("服务器返回了无效的跳转或表单地址")
    try:
        return urljoin(url, location)
    except ValueError:
        raise RuntimeError("服务器返回了无效的跳转或表单地址") from None


def _trusted(url: str, allowed: set) -> tuple[str, str, int]:
    try:
        origin = _origin(url)
    except ValueError:
        raise RuntimeError("已阻止不安全的跳转或表单地址") from None
    if origin not in allowed:
        raise RuntimeError("已阻止跳转或提交到未授权的来源，请检查登录配置或会话是否有效")
    return origin


def _proxy_url(value: str) -> str:
    if value in (None, ""):
        return ""
    try:
        if not isinstance(value, str) or any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in value):
            raise ValueError
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https", "socks5", "socks5h"} or not parts.hostname
                or not parts.port or parts.username is not None or "%" in parts.netloc
                or parts.path not in {"", "/"} or "?" in value or "#" in value):
            raise ValueError
    except ValueError:
        raise ValueError("proxy 必须是带端口且不含账号密码的 HTTP(S) 或 SOCKS5 地址，或留空") from None
    return value


def _session(proxy: str):
    try:
        from curl_cffi.requests import Session
        from curl_cffi import CurlOpt
    except ImportError:
        return BuiltinSession(proxy)

    # 空代理时显式设置 CURLOPT_PROXY=""，不继承宿主的 HTTP(S)_PROXY。
    return Session(proxy=proxy or None, trust_env=False, verify=True,
                   curl_options={CurlOpt.PROXY: b""} if not proxy else None)


class _Transport:
    def __init__(self, stack: ExitStack, proxy: str):
        self._stack = stack
        self._proxy = proxy
        self._sessions = {}

    def request(self, method: str, url: str, allowed: set, **kwargs):
        origin = _trusted(url, allowed)
        try:
            if origin not in self._sessions:
                session = self._stack.enter_context(_session(self._proxy))
                self._sessions[origin] = session  # 不跨源共享 Cookie Jar
            return self._sessions[origin].request(
                method, url, timeout=20, allow_redirects=False, **kwargs,
            )
        except BuiltinError:
            raise
        except Exception:
            # 底层异常可能包含用户配置的地址、票据或代理信息。
            raise RuntimeError("HTTPS 请求失败，请检查网络、代理或证书配置") from None

    def get(self, url: str, allowed: set, *, cookie: str = ""):
        headers = {"Cookie": cookie} if cookie else {}
        url = _safe_upgrade(url, allowed)
        for _ in range(9):
            response = self.request("GET", url, allowed, headers=headers)
            if response.status_code == 200:
                return response, url
            if response.status_code not in _REDIRECTS:
                raise RuntimeError(f"HTTPS GET 未成功（状态码 {response.status_code}），请检查地址或登录状态")
            url = _safe_upgrade(_target(url, response.headers.get("location", "")), allowed)
        raise RuntimeError("HTTPS 跳转次数过多，请检查地址和登录状态")


def _login_redirect(response, url: str) -> str:
    # 不重发凭据 POST，尤其不跟随 307/308 的跨来源重投。
    if response.status_code not in {301, 302, 303}:
        if response.status_code == 200:
            _reject_visible_challenge(_soup(response.text))
        raise RuntimeError("未能完成正常登录，请检查凭据、站点流程或是否需要验证码/多因素认证")
    return _target(url, response.headers.get("location", ""))


def _post(transport: _Transport, url: str, page_url: str, origin: tuple, data: dict):
    parts = urlsplit(page_url)
    return transport.request(
        "POST", url, {origin}, data=data,
        headers={"Origin": f"{parts.scheme}://{parts.netloc}", "Referer": page_url},
    )


def _direct(transport: _Transport, login_url: str, grade_origin: tuple, username: str, password: str):
    origin = _origin(login_url)
    encoded = "%%%".join(base64.b64encode(value.encode()).decode("ascii") for value in (username, password))
    response = _post(transport, login_url, login_url, origin, {
        "userAccount": username, "userPassword": password, "encoded": encoded,
    })
    transport.get(_login_redirect(response, login_url), {origin, grade_origin})


def _upgrade_service(url: str) -> str:
    """兼容旧站点的 HTTP 字面地址；调用方须核验升级后的来源白名单。"""
    scheme, host, port = _origin(url, allow_http=True)
    if scheme == "https":
        return url
    parts = urlsplit(url)
    host = f"[{host}]" if ":" in host else host
    return urlunsplit(("https", host if port == 80 else f"{host}:{port}", parts.path, parts.query, ""))


def _safe_upgrade(url: str, allowed: set) -> str:
    try:
        upgraded = _upgrade_service(url)
    except ValueError:
        raise RuntimeError("已阻止不安全的跳转地址") from None
    _trusted(upgraded, allowed)
    return upgraded


def _reject_visible_challenge(soup):
    names = ("captcha", "validatecode", "verifycode", "verificationcode", "randcode", "authcode", "验证码", "otp", "totp")
    for field in soup.find_all("input"):
        if (field.get("type", "text").lower() == "hidden" or field.has_attr("hidden")
                or any(parent.has_attr("hidden") for parent in field.parents if hasattr(parent, "has_attr"))):
            continue
        identity = " ".join(str(field.get(attr, "")).lower() for attr in ("id", "name", "placeholder", "aria-label"))
        if any(name in identity for name in names):
            raise RuntimeError("登录页面要求验证码或多因素认证，请正常完成登录后使用会话路线")


def _cas_service(config: dict, cas_url: str, grade_origin: tuple) -> tuple[str, str]:
    parts = urlsplit(cas_url)
    service_values = [value for key, value in parse_qsl(parts.query, keep_blank_values=True) if key == "service"]
    if len(service_values) > 1:
        raise ValueError("cas_url 只能包含一个 service 参数")
    callback = _configured_url(config, "login_url") if config.get("login_url") else None
    if callback and _origin(callback) != grade_origin:
        raise ValueError("CAS 的 login_url 回调必须与 grade_url 使用同一 HTTPS 来源，否则无法共享会话 Cookie")
    if service_values:
        service = service_values[0]
    elif callback:
        service = callback
        query = f"{parts.query}&" if parts.query else ""
        cas_url = urlunsplit(parts._replace(query=query + urlencode({"service": service})))
    else:
        raise ValueError("CAS 路线需要在 cas_url 配置 service，或在 login_url 配置服务回调地址")
    try:
        service = _upgrade_service(service)
    except ValueError:
        raise ValueError("CAS service 必须是有效的服务回调地址") from None
    if _origin(service) != grade_origin:
        raise ValueError("CAS 的 service 回调必须与 grade_url 使用同一 HTTPS 来源，否则无法共享会话 Cookie")
    if callback and (urlsplit(service).path or "/") != (urlsplit(callback).path or "/"):
        raise ValueError("cas_url 的 service 路径与 login_url 的服务回调路径不一致")
    return cas_url, service


def _cas(transport: _Transport, cas_url: str, service: str, grade_origin: tuple,
         username: str, password: str):
    origin = _origin(cas_url)
    response, page_url = transport.get(cas_url, {origin})
    soup = _soup(response.text)
    _reject_visible_challenge(soup)
    if any(soup.find("input", attrs={attr: name}) for attr in ("name", "id") for name in ("rsa", "lt")):
        raise RuntimeError("此 CAS 使用不支持的自定义认证表单，请正常登录后使用授权会话路线")
    forms = [form for form in soup.find_all("form")
             if form.find("input", attrs={"name": "username"})
             and form.find("input", attrs={"name": "password", "type": "password"})]
    if len(forms) != 1:
        raise RuntimeError("CAS 未返回唯一的标准用户名密码表单，请正常登录后使用授权会话路线")
    form = forms[0]
    if form.find("script") or any(tag.get("onsubmit") for tag in (form,)):
        raise RuntimeError("CAS 表单需要脚本认证，请正常登录后使用授权会话路线")
    execution = form.find("input", attrs={"name": "execution"})
    if not execution or not execution.get("value") or form.get("method", "get").lower() != "post":
        raise RuntimeError("CAS 表单缺少有效的 POST 登录参数")
    action = _target(page_url, form["action"]) if form.get("action") else page_url
    _trusted(action, {origin})
    response = _post(transport, action, page_url, origin, {
        "username": username, "password": password,
        "execution": execution["value"], "_eventId": "submit",
    })
    try:
        target = _upgrade_service(_login_redirect(response, action))
    except ValueError:
        raise RuntimeError("CAS 返回了不安全的服务回调地址") from None
    try:
        _trusted(target, {grade_origin})
    except RuntimeError:
        raise RuntimeError("CAS 返回的服务回调必须与 grade_url 使用同一 HTTPS 来源") from None
    returned = urlsplit(target)
    tickets = [value for key, value in parse_qsl(returned.query) if key == "ticket"]
    if (returned.path or "/") != (urlsplit(service).path or "/") or len(tickets) != 1:
        raise RuntimeError("CAS 未向已配置的服务回调返回有效票据，请检查账号及认证配置")
    transport.get(target, {grade_origin})


def fetch_http(config: dict) -> list[dict[str, str]]:
    route = config.get("route")
    if route not in ("direct", "cas", "session"):
        raise ValueError("HTTP 登录路线应为 direct、cas 或 session")
    grade_url = _configured_url(config, "grade_url")
    grade_origin = _origin(grade_url)
    proxy = _proxy_url(config.get("proxy"))
    cookie = ""
    if route == "session":
        cookie = _bound_cookie(config, grade_origin)
    else:
        username, password = config.get("username"), config.get("password")
        if not all(isinstance(value, str) and value for value in (username, password)):
            raise ValueError("请配置用户名及密码")
        for value in (username, password):
            if any(0xD800 <= ord(c) <= 0xDFFF for c in value):
                raise ValueError("用户名或密码包含无效字符")
        if route == "direct":
            login_url = _configured_url(config, "login_url")
        else:
            cas_url, service = _cas_service(config, _configured_url(config, "cas_url"), grade_origin)

    with ExitStack() as stack:
        transport = _Transport(stack, proxy)
        if route == "direct":
            _direct(transport, login_url, grade_origin, username, password)
        elif route == "cas":
            _cas(transport, cas_url, service, grade_origin, username, password)
        response, _ = transport.get(grade_url, {grade_origin}, cookie=cookie)
        return parse_grades(response.text)
