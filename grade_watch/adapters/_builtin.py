"""教务适配器的标准库后备。登录、跳转和成绩校验仍由 jw_client 统一处理。"""
from contextlib import AbstractContextManager
from html.parser import HTMLParser
from http.cookiejar import CookieJar
import re
import ssl
from types import SimpleNamespace
from urllib import request
from urllib.parse import urlencode, urlsplit


class BuiltinError(ValueError):
    """可直接展示的本地配置或响应限制错误，不包含远端数据。"""


class _Node:
    """只实现教务表格和 CAS 校验所用的标签查询。"""
    def __init__(self, name, attrs, parent=None):
        self.name = name
        self.attrs = {key: value or '' for key, value in attrs}
        self.parent = parent
        self.children = []

    def get(self, key, default=None):
        return self.attrs.get(key, default)

    def __getitem__(self, key):
        return self.attrs[key]

    def has_attr(self, key):
        return key in self.attrs

    @property
    def parents(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def find_parent(self, name):
        return next((node for node in self.parents if node.name == name), None)

    def _tags(self, recursive):
        for child in self.children:
            if isinstance(child, _Node):
                yield child
                if recursive:
                    yield from child._tags(True)

    def find_all(self, name, attrs=None, recursive=True, **kwargs):
        names = (name,) if isinstance(name, str) else name
        filters = attrs or kwargs
        return [node for node in self._tags(recursive) if node.name in names
                and all(node.get(k) == v for k, v in filters.items())]

    def find(self, name, attrs=None):
        return next(iter(self.find_all(name, attrs)), None)

    def get_text(self):
        if self.name in ('script', 'style', 'template'):
            return ''
        return ''.join(c if isinstance(c, str) else c.get_text() for c in self.children)


class _Parser(HTMLParser):
    _VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())

    def __init__(self):
        super().__init__()
        self.stack = [_Node('', [])]
        self.count = 0

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > 100_000 or len(self.stack) > 128:
            raise BuiltinError('页面结构过于复杂，已停止解析')
        node = _Node(tag, attrs, self.stack[-1])
        if len(node.attrs) != len(attrs):
            raise BuiltinError('页面含重复标签属性，已拒绝解析')
        self.stack[-1].children.append(node)
        if tag not in self._VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].name == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def parse_html(html):
    parser = _Parser()
    parser.feed(html)
    parser.close()
    return parser.stack[0]


_MAX_BYTES = 4 * 1024 * 1024


def _decode(body, content_type):
    # 只接受常见中文网页编码，不能让远端选择任意 Python codec。
    meta = re.search(br'<meta\b[^>]*charset\s*=\s*["\']?([\w-]+)', body[:4096], re.I)
    header = re.search(r'charset\s*=\s*["\']?([\w-]+)', content_type, re.I)
    charset = header[1] if header else (meta[1].decode('ascii') if meta else '')
    encodings = ['utf-8-sig', 'gb18030']
    if charset.lower() in {'gbk', 'gb2312', 'gb18030', 'cp936'}:
        encodings.reverse()
    elif charset.lower() == 'big5':
        encodings.insert(0, 'big5')
    for encoding in encodings:
        try:
            return body.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise BuiltinError('无法识别网页编码，已拒绝本次结果')


class _RawStatus(request.HTTPErrorProcessor):
    # 保留原始状态码和 Location；不触发 urllib 的自动跳转和认证重试。
    def https_response(self, req, response):
        return response


class BuiltinSession(AbstractContextManager):
    def __init__(self, proxy):
        if proxy and urlsplit(proxy).scheme != 'http':
            raise BuiltinError('内置 HTTPS 客户端仅支持 HTTP 代理（http://主机:端口）或直连，请更改代理或留空')
        self.proxy = urlsplit(proxy).netloc
        self.cookies = CookieJar()
        self.opener = request.build_opener(
            request.ProxyHandler({}), request.HTTPSHandler(context=ssl.create_default_context()),
            request.HTTPCookieProcessor(self.cookies), _RawStatus(),
        )

    def __exit__(self, *exc):
        self.cookies.clear()
        self.opener.close()

    def request(self, method, url, *, timeout, allow_redirects, headers, data=None):
        if allow_redirects or urlsplit(url).scheme != 'https':
            raise BuiltinError('内置客户端只允许单次 HTTPS 请求')
        payload = urlencode(data).encode('ascii') if data is not None else None
        req = request.Request(url, data=payload, headers=headers, method=method)
        if self.proxy:
            # 显式 CONNECT，不调用读取系统 no_proxy 设置的 proxy_bypass。
            req.add_unredirected_header('Host', req.host)
            req.set_proxy(self.proxy, 'http')
        with self.opener.open(req, timeout=timeout) as response:
            text = ''
            if response.status == 200:
                size = response.headers.get('Content-Length')
                if size is not None and int(size) > _MAX_BYTES:
                    raise BuiltinError('网页超过下载大小限制')
                body = response.read(_MAX_BYTES + 1)
                if len(body) > _MAX_BYTES:
                    raise BuiltinError('网页超过下载大小限制')
                if size is not None and len(body) != int(size):
                    raise BuiltinError('网页下载不完整，已拒绝本次结果')
                text = _decode(body, response.headers.get('Content-Type', ''))
            return SimpleNamespace(status_code=response.status, headers=response.headers, text=text)
