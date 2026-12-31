# -*- coding: utf-8 -*-
"""中国农业大学教务系统（强智科技）纯 HTTP 客户端。

不含 Selenium、不启浏览器。两条登录通路均经实测验证：

1. **强智直登**（``CrawlerClient.login_direct``）
   教研系统自身账号密码，POST ``/jsxsd/xk/LoginToXk``，
   参数 ``encoded = base64(账号) + "%%%" + base64(密码)"``。

2. **CAS 统一认证**（``CrawlerClient.login_cas``）
   适用于只用统一身份认证的账号（其 CAS 密码与教务密码是两套）。
   CAS 登录拿到 ticket 后，经 ``/jsxsd/sso.jsp`` 换票进入教务系统。

同一个会话可下载两种**互不替代**的官方 PDF，按「成绩呈现方式」区分命名：

* ``fetch_percent_pdf`` —— **百分制成绩单**：官方「学生成绩卡」，
  ``/jsxsd/kscj/printXscjk``，分数形如 79.2 / 91，含学时与学分，不加密、无签章。
* ``fetch_grade_pdf`` —— **等级制成绩单**：官方「主修成绩单(中文)」，
  ``/jsxsd/kxzm/kxzmDownload``，成绩形如 A / B+ / P，含学分与绩点，加密且带签章。

另外提供**单门课的过程分**查询（平时 / 期末）：

* ``parse_score_courses(html)`` —— 从成绩表解析每门课的 ``cj0708id``
* ``fetch_score_items(cj0708id)`` —— GET ``/jsxsd/view/kscj/cxcjxm.jsp``，
  返回 ``ScoreItemResult``，``items`` 形如 ``{"平时成绩": "A", "期末成绩": "B"}``。
  服务端对 P/EX/四六级等课程不记过程分，此时 ``items`` 为空但请求成功。
  该接口**不校验成绩归属**（只按 cj0708id 查），复用时注意不要把别人的 id 传进来。

代码里统一用 ``percent`` / ``grade``；旧的 ``score_card`` / ``transcript`` 名称
保留为兼容别名（旧字段 ``ScoreResult.card`` / ``.transcript`` 同样保留）。

配套的 PDF 工具（``is_pdf``/``is_encrypted``/``has_signature``/``unlock_pdf_bytes``/
``save_pdf``）也内嵌在本模块里，无需额外模块；不做文本提取/转换。

两条通路都踩过同一个坑，已在本模块内处理：

* 服务端 302 的 ``Location`` 是 ``http://``，但教务服务器只监听 443。
  浏览器靠 HSTS 自动升级为 https，Python 里必须手动逐跳改写，
  否则会去连 80 端口并超时。见 ``_follow_https``。
* CAS 的 ``service`` 参数**必须写作** ``http://``：ticket 与 service 字符串
  严格绑定，写成 ``https://`` 会被教务端拒绝。
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, unquote, urljoin

from curl_cffi import requests as cr
from curl_cffi.requests.cookies import Cookies

from .cau_des import str_enc

try:  # 新版装 pypdf；老环境只有 PyPDF2
    from pypdf import PdfReader, PdfWriter
except Exception:  # noqa: BLE001
    from PyPDF2 import PdfReader, PdfWriter  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ 常量
JW_BASE = "https://newjw.cau.edu.cn"
LOGIN_PAGE = f"{JW_BASE}/jsxsd/framework/xsMainV.jsp"
LOGIN_POST = f"{JW_BASE}/jsxsd/xk/LoginToXk"
SCORE_URL = f"{JW_BASE}/jsxsd/kscj/cjcx_list"
#: 单门课的「项目成绩」明细（平时成绩 / 期末成绩），参数是成绩表每行的 cj0708id。
#: 返回 HTML 片段（``#dataList`` 三列：序号 / 成绩项目名称 / 成绩），不是 JSON。
SCORE_ITEM_URL = f"{JW_BASE}/jsxsd/view/kscj/cxcjxm.jsp"

#: PDF 是服务端**实时渲染**的大文件（0.3~0.9MB）。教务慢的时候只有几 KB/s，
#: 用通用的 30s 超时会在下到一半时被判失败；而每次重试都会让服务端重新渲染一遍，
#: 越试越慢。所以 PDF 单独用更长的超时、更少的重试：宁可多等，也别把半截成果扔掉。
PDF_TIMEOUT = 180
PDF_RETRIES = 2

#: 【百分制成绩单】官方「学生成绩卡」：分数是百分制（79.2 / 91 / P），含学时与学分，
#: 不加密、无签章。教务里对应 ``printXscjk``。
PERCENT_PDF_URL = f"{JW_BASE}/jsxsd/kscj/printXscjk?dytype_11437=1"
#: 旧名，保留兼容（历史上叫 EXPORT_PDF_URL / 成绩卡）
EXPORT_PDF_URL = PERCENT_PDF_URL

#: 【等级制成绩单】官方「主修成绩单(中文)」：成绩是等级制（A / B+ / P），含学分与绩点，
#: 加密且带数字签章。教务里对应 kxzm 可信证明。
#: 证明生成页由模板 ``manageid`` 决定，页面会现发一个一次性的 ``generationid``；
#: 点「下载」实际是 POST 到 ``/jsxsd/kxzm/kxzmDownload``。
KXZM_MANAGEID = "C441F862110F2785E053B65DCDCA32EE"
GRADE_PAGE_URL = (f"{JW_BASE}/jsxsd/kxzm/kxzm_generation"
                  f"?manageid={KXZM_MANAGEID}&tktime=2783607684000")
GRADE_DOWNLOAD_URL = f"{JW_BASE}/jsxsd/kxzm/kxzmDownload"
#: 旧名，保留兼容（历史上叫 TRANSCRIPT_* / 主修成绩单）
TRANSCRIPT_PAGE_URL = GRADE_PAGE_URL
TRANSCRIPT_DOWNLOAD_URL = GRADE_DOWNLOAD_URL

CAS_BASE = "https://onecas.cau.edu.cn"
CAS_ENTRY = f"{CAS_BASE}/tpass"
# service 必须用 http://（与 CAS 的 ticket 绑定规则一致）
CAS_SERVICE = "http://newjw.cau.edu.cn/jsxsd/sso.jsp?jumpUrl=/xsxk/xklc_list"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


class LoginError(RuntimeError):
    """登录失败（密码错误、需要验证码、页面结构变化等）。"""


# ================================================================== PDF 工具
# 内嵌在本模块里：加密/签章判定、空口令解锁、文件名解析、落盘。
# 只依赖 pypdf/PyPDF2，不牵扯浏览器；不做文本提取。
PDF_MAGIC = b"%PDF-"
_ILLEGAL_NAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


def is_pdf(data: bytes) -> bool:
    """按魔数判断是否为 PDF。"""
    return bool(data) and data[:5] == PDF_MAGIC


def safe_filename(name: str, default: str = "成绩单") -> str:
    """清洗成 Windows 合法文件名（保留中文与括号）。"""
    name = _ILLEGAL_NAME_CHARS.sub("_", (name or "").strip().strip('"')).strip(" .")
    return name or default


def decode_disposition_filename(header: str) -> str:
    """解析 ``Content-Disposition`` 里的文件名。

    教务端两种写法都出现过：
    * ``filename=2024xxx_%E4%B8%BB%E4%BF%AE...pdf``（URL 编码的 UTF-8）
    * ``filename="2024xxx_主修成绩单(中文).pdf"``（中文原始字节）
    """
    if not header:
        return ""
    m = re.search(r"filename\*\s*=\s*([^;]+)", header, re.I)
    if m:
        raw = m.group(1).strip().strip('"')
        if "''" in raw:
            raw = raw.split("''", 1)[1]
        return unquote(raw)
    m = re.search(r'filename\s*=\s*"?([^";]+)"?', header, re.I)
    if not m:
        return ""
    raw = m.group(1).strip()
    if "%" in raw:
        return unquote(raw)
    try:  # requests/curl_cffi 可能按 latin-1 解码，中文要还原成 GBK
        return raw.encode("latin-1").decode("gbk")
    except Exception:  # noqa: BLE001
        return raw


def _open_pdf(data: bytes) -> PdfReader:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("PDF 已加密且空口令无法解锁")
    return reader


def is_encrypted(data: bytes) -> bool:
    """是否加密（成绩卡不加，主修成绩单加）。"""
    try:
        return PdfReader(io.BytesIO(data)).is_encrypted
    except Exception:  # noqa: BLE001
        return False


def has_signature(data: bytes) -> bool:
    """粗判是否含数字签章（``/ByteRange`` 或 ``/Sig``）。"""
    return b"/ByteRange" in (data or b"") or b"/Sig" in (data or b"")


def page_count(data: bytes) -> int:
    try:
        return len(_open_pdf(data).pages)
    except Exception:  # noqa: BLE001
        return 0


def unlock_pdf_bytes(data: bytes) -> bytes:
    """空口令解密后重写为无加密 PDF。

    注意：重写会让原有数字签章失效，只在需要「可复制/可编辑」副本时用。
    """
    reader = _open_pdf(data)
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    if reader.metadata:
        try:
            writer.add_metadata({k: str(v) for k, v in reader.metadata.items() if v})
        except Exception:  # noqa: BLE001
            pass
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def save_pdf(path: str | Path, data: bytes, *, unlock: bool = False) -> dict:
    """保存 PDF 原样字节，可选额外生成「已解锁」副本（不做文本转换）。

    返回 ``{"pdf", "unlocked", "bytes", "encrypted", "signed", "pages", "error"}``；
    ``unlocked`` 为 ``None`` 表示没生成或失败。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)

    info: dict = {
        "pdf": str(path), "unlocked": None,
        "bytes": len(data), "encrypted": is_encrypted(data),
        "signed": has_signature(data), "pages": page_count(data), "error": None,
    }

    if unlock and info["encrypted"]:
        try:
            upath = path.with_name(f"{path.stem}_已解锁{path.suffix}")
            upath.write_bytes(unlock_pdf_bytes(data))
            info["unlocked"] = str(upath)
        except Exception as e:  # noqa: BLE001
            info["error"] = f"解锁失败: {type(e).__name__}: {e}"

    return info


def pdf_content_hash(data: bytes | str | Path) -> str:
    """PDF「内容指纹」：只哈希每页的内容流与页面尺寸。

    教务的 PDF 每次请求都由服务端重新渲染：文件字节数、内部对象编号、
    生成时间都会变（所以整文件 MD5 每轮都不一样），但**同样的成绩数据
    渲染出来的内容流是一样的**。用它比对「PDF 内容有没有变」才靠谱。

    读取失败时退回整文件 MD5，保证不抛异常。
    """
    try:
        raw = data if isinstance(data, (bytes, bytearray)) else Path(data).read_bytes()
        reader = _open_pdf(raw)
        digest = hashlib.sha256()
        for page in reader.pages:
            contents = page.get_contents()
            digest.update(contents.get_data() if contents is not None else b"")
            digest.update(str(page.mediabox).encode())
        return digest.hexdigest()
    except Exception:  # noqa: BLE001
        try:
            raw = data if isinstance(data, (bytes, bytearray)) else Path(data).read_bytes()
            return hashlib.md5(bytes(raw)).hexdigest()
        except Exception:  # noqa: BLE001
            return ""


@dataclass
class PdfDoc:
    """一个下载到的官方 PDF。

    ``kind`` 只有两种，和成绩呈现方式一一对应：

    * ``"percent"`` —— 百分制成绩单（成绩卡，分数形如 79.2 / 91）
    * ``"grade"``   —— 等级制成绩单（主修成绩单，成绩形如 A / B+ / P，带绩点）
    """

    kind: str                       # "percent" 或 "grade"
    data: bytes
    title: str = ""                 # 站点上的名称，如「主修成绩单(中文)」
    filename: str = ""              # 服务端建议的文件名（已解码）

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def label(self) -> str:
        """中文名，用于打印与文件名。"""
        return "百分制成绩单" if self.kind == "percent" else "等级制成绩单"


@dataclass
class ScoreResult:
    """一次抓取的结果。"""

    username: str
    route: str                      # "direct" 或 "cas"
    html: str = ""                  # 成绩页 HTML
    percent: PdfDoc | None = None   # 百分制成绩单（printXscjk 成绩卡）
    grade: PdfDoc | None = None     # 等级制成绩单（kxzm 主修成绩单，带签章）
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return bool(self.rows)

    # ---- 旧字段名（兼容历史代码/探针） ----
    @property
    def card(self) -> PdfDoc | None:
        """旧名：百分制成绩单。"""
        return self.percent

    @property
    def transcript(self) -> PdfDoc | None:
        """旧名：等级制成绩单。"""
        return self.grade

    @property
    def pdf(self) -> bytes:
        """旧名：默认返回百分制成绩单字节。"""
        return self.percent.data if self.percent else b""


@dataclass
class ScoreItemResult:
    """一门课的「项目成绩」明细。

    ``items`` 形如 ``{"平时成绩": "A", "期末成绩": "B"}``；服务端对部分课程
    （通过/免修/四六级等）不记过程分，此时 ``items`` 为空且 ``error`` 为空。
    ``status`` 是 HTTP 状态码，0 表示请求本身失败。
    """

    cj0708id: str
    items: dict[str, str] = field(default_factory=dict)
    status: int = 0
    error: str = ""

    @property
    def ok(self) -> bool:
        """请求成功（不代表一定有成绩项）。"""
        return self.status == 200 and not self.error

    @property
    def has_items(self) -> bool:
        return bool(self.items)


# ------------------------------------------------------------------ 工具
class CrawlerClient:
    """教务系统会话客户端。用法::

        with CrawlerClient() as c:
            res = c.fetch_scores("2024xxxx", "密码", route="auto")
            print(res.rows)
    """

    def __init__(self, timeout: int = 30, impersonate: str = "chrome",
                 retries: int = 3, retry_delay: float = 1.5,
                 verify_login_state: bool = True,
                 proxy: str | None = None):
        self.timeout = timeout
        self.impersonate = impersonate
        self.retries = max(1, retries)
        self.retry_delay = max(0.0, retry_delay)
        #: 可选代理，形如 ``socks5h://127.0.0.1:1080``（docker-easyconnect）
        #: 或 ``http://127.0.0.1:8888``。None / 空串 = 直连。
        self.proxy = (proxy or "").strip() or None
        session_kwargs: dict = {"impersonate": impersonate}
        if self.proxy:
            session_kwargs["proxies"] = {"http": self.proxy, "https": self.proxy}
        self.session = cr.Session(**session_kwargs)
        self.session.headers.update({"User-Agent": UA,
                                     "Accept-Language": "zh-CN,zh;q=0.9"})
        self.logged_in_user: str | None = None
        self.route: str | None = None
        # 各步骤累计耗时（秒），供调用方打印明细
        self.timings: dict[str, float] = {}

    # -------------------------------------------------- 计时
    def tick(self, key: str, started: float) -> float:
        """把 ``time.time() - started`` 累加到 ``self.timings[key]``。"""
        elapsed = time.time() - started
        self.timings[key] = self.timings.get(key, 0.0) + elapsed
        return elapsed

    # -------------------------------------------------- 上下文管理
    def __enter__(self) -> "CrawlerClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:  # noqa: BLE001
            pass

    def clone(self) -> "CrawlerClient":
        """复制一份「已登录」的会话，供并发分支使用。

        curl_cffi 的 ``Session`` 不是线程安全的：多个线程共用一个实例会互相
        踩 libcurl 句柄和 cookie 写回。这里把 cookie jar 深拷贝到新 Session，
        两条分支各自持有独立的连接池，但**不需要重新登录**（JSESSIONID 等
        原样带过去），因此可以安全地并发下载两份 PDF。
        """
        other = CrawlerClient(timeout=self.timeout, impersonate=self.impersonate,
                              retries=self.retries, retry_delay=self.retry_delay,
                              proxy=self.proxy)
        other.session.cookies = Cookies(self.session.cookies)
        other.logged_in_user = self.logged_in_user
        other.route = self.route
        return other

    # -------------------------------------------------- 底层请求
    def _follow_https(self, url: str, referer: str | None = None,
                      max_hops: int = 10):
        """手动逐跳跟随重定向，每跳都把 http:// 改写为 https://。

        教务服务器只监听 443，服务端返回的 http:// 链接直接请求会超时；
        浏览器靠 HSTS 自动升级，这里显式做同样的事。
        """
        resp = None
        url = re.sub(r"^http://", "https://", url or "", flags=re.I)
        for _ in range(max_hops):
            headers = {"Referer": referer} if referer else {}
            resp = self.session.get(url, timeout=self.timeout,
                                    allow_redirects=False, headers=headers)
            loc = resp.headers.get("location")
            if resp.status_code in (301, 302, 303, 307, 308) and loc:
                url = re.sub(r"^http://", "https://", urljoin(url, loc), flags=re.I)
                continue
            break
        return resp

    def _get(self, url: str, retries: int | None = None, **kw):
        attempts = max(1, retries if retries is not None else self.retries)
        kw.setdefault("timeout", self.timeout)
        last = None
        for attempt in range(attempts):
            try:
                return self.session.get(url, **kw)
            except Exception as e:  # noqa: BLE001
                last = e
                logger.warning("GET %s 第 %d 次失败: %s", url, attempt + 1, e)
                if attempt < attempts - 1:
                    time.sleep(self.retry_delay * (2 ** attempt))
        raise LoginError(f"GET {url} 连续 {attempts} 次失败: {last}")

    def _post(self, url: str, timeout: float | None = None,
              retries: int | None = None, **kw):
        attempts = max(1, retries if retries is not None else self.retries)
        last = None
        for attempt in range(attempts):
            try:
                return self.session.post(url, timeout=timeout or self.timeout, **kw)
            except Exception as e:  # noqa: BLE001
                last = e
                logger.warning("POST %s 第 %d 次失败: %s", url, attempt + 1, e)
                if attempt < attempts - 1:
                    time.sleep(self.retry_delay * (2 ** attempt))
        raise LoginError(f"POST {url} 连续 {attempts} 次失败: {last}")

    # -------------------------------------------------- 登录：强智直登
    def login_direct(self, username: str, password: str) -> None:
        """教务系统自身账号密码登录。失败抛 LoginError。"""
        logger.info("[直登] %s 登录中...", username)
        self._get(LOGIN_PAGE)

        encoded = (base64.b64encode(username.encode()).decode()
                   + "%%%"
                   + base64.b64encode(password.encode()).decode())
        r = self.session.post(
            LOGIN_POST,
            data={"userAccount": username, "userPassword": password, "encoded": encoded},
            timeout=self.timeout,
            allow_redirects=False,
            headers={"Referer": LOGIN_PAGE, "Origin": JW_BASE},
        )

        if r.status_code == 200:
            raise LoginError(self._extract_msg(r.text) or "用户名或密码错误")
        if r.status_code != 302:
            raise LoginError(f"登录返回异常状态码 {r.status_code}")

        self._follow_https(r.headers.get("location", ""), referer=LOGIN_PAGE)
        self.logged_in_user = username
        self.route = "direct"
        logger.info("[直登] %s 登录成功", username)

    # -------------------------------------------------- 登录：CAS
    def login_cas(self, username: str, password: str) -> None:
        """统一身份认证登录（密码为 CAS 密码，可能与教务密码不同）。"""
        logger.info("[CAS ] %s 登录中...", username)
        entry = f"{CAS_ENTRY}?service={quote(CAS_SERVICE, safe='')}"
        r = self._get(entry, allow_redirects=True)

        lt_m = re.search(r'id="lt"[^>]*value="([^"]+)"', r.text)
        if not lt_m:
            raise LoginError("CAS 登录页未找到 lt 参数（页面结构可能已变化）")
        ex_m = re.search(r'name="execution"\s+value="([^"]+)"', r.text)

        rsa = str_enc(username + password + lt_m.group(1), "1", "2", "3")
        r2 = self.session.post(
            r.url,
            data={"rsa": rsa, "ul": str(len(username)), "pl": str(len(password)),
                  "sl": "0", "lt": lt_m.group(1),
                  "execution": ex_m.group(1) if ex_m else "e1s1",
                  "_eventId": "submit"},
            timeout=self.timeout,
            allow_redirects=False,
            headers={"Referer": r.url, "Origin": CAS_BASE},
        )

        loc = r2.headers.get("location", "")
        if "ticket=" not in loc:
            raise LoginError(self._extract_msg(r2.text) or "CAS 未返回 ticket（账号或密码错误）")

        self._follow_https(loc, referer=r.url)
        self.logged_in_user = username
        self.route = "cas"
        logger.info("[CAS ] %s 登录成功", username)

    def login(self, username: str, password: str, route: str = "auto",
              cas_password: str | None = None) -> str:
        """统一登录入口。

        route: "direct" / "cas" / "auto"（先直登，失败再 CAS）
        返回实际使用的通路名。
        """
        started = time.time()
        try:
            if route == "direct":
                self.login_direct(username, password)
                return "direct"
            if route == "cas":
                self.login_cas(username, cas_password or password)
                return "cas"

            # auto
            try:
                self.login_direct(username, password)
                return "direct"
            except LoginError as e:
                logger.info("[auto] 直登失败（%s），改用 CAS", e)
            self.login_cas(username, cas_password or password)
            return "cas"
        finally:
            self.tick("登录", started)

    # -------------------------------------------------- 抓取
    @staticmethod
    def _extract_msg(html: str) -> str:
        m = re.search(r'id="showMsg"[^>]*>(.*?)</', html or "", re.S)
        if m:
            return m.group(1).strip()
        m = re.search(r'id="errormsg"[^>]*>(.*?)</', html or "", re.S)
        return m.group(1).strip() if m else ""

    @staticmethod
    def is_login_page(html: str, url: str = "") -> bool:
        """结构判定：登录页有密码框 / 提示「请先登录」。"""
        if "tpass/login" in (url or ""):
            return True
        low = (html or "").lower()
        return ('id="useraccount"' in low
                or "请先登录系统" in (html or "")
                or 'id="loginform"' in low and 'id="pd"' in low)

    @staticmethod
    def parse_scores(html: str) -> tuple[list[str], list[list[str]]]:
        """解析成绩表。强智成绩表固定 id 为 dataList。"""
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html or "", "lxml")

        table = soup.find("table", id="dataList")
        if table is None:
            # 兜底：按表头语义定位
            for t in soup.find_all("table"):
                heads = [th.get_text(strip=True) for th in t.find_all("th")]
                if "课程名称" in heads and "成绩" in heads:
                    table = t
                    break
        if table is None:
            return [], []

        rows = table.find_all("tr")
        if not rows:
            return [], []

        def clean(s: str) -> str:
            return s.replace("\xa0", " ").strip()

        headers = [clean(c.get_text()) for c in rows[0].find_all(["th", "td"])]
        data: list[list[str]] = []
        for row in rows[1:]:
            cells = [clean(c.get_text()) for c in row.find_all(["td", "th"])]
            if any(cells):
                data.append(cells)
        return headers, data

    @staticmethod
    def parse_score_courses(html: str) -> list[dict]:
        """解析成绩表每行的「学期/课程号/课程名/学分/总评 + cj0708id」。

        返回的 ``cj0708id`` 就是 ``fetch_score_items()`` 需要的参数。
        表格结构变化时按表头名定位，取不到再退回强智的固定列序。
        """
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html or "", "lxml")
        table = soup.find("table", id="dataList")
        if table is None:
            for t in soup.find_all("table"):
                heads = [th.get_text(strip=True) for th in t.find_all("th")]
                if "课程名称" in heads and "成绩" in heads:
                    table = t
                    break
        if table is None:
            return []

        trs = table.find_all("tr")
        if len(trs) < 2:
            return []

        def clean(s: str) -> str:
            return s.replace("\xa0", " ").strip()

        headers = [clean(c.get_text()) for c in trs[0].find_all(["th", "td"])]

        def col(name: str, default: int) -> int:
            try:
                return headers.index(name)
            except ValueError:
                return default

        i_term = col("开课学期", 1)
        i_code = col("课程编号", 2)
        i_name = col("课程名称", 3)
        i_credit = col("学分", 4)
        i_total = col("成绩", 5)

        courses: list[dict] = []
        for tr in trs[1:]:
            cells = [clean(c.get_text()) for c in tr.find_all(["td", "th"])]
            m = re.search(r"cj0708id=([0-9A-Fa-f]{32})", str(tr))
            if not m:
                continue

            def cell(i: int) -> str:
                return cells[i] if 0 <= i < len(cells) else ""

            courses.append({
                "term": cell(i_term),
                "code": cell(i_code),
                "name": cell(i_name),
                "credit": cell(i_credit),
                "total": cell(i_total),
                "cj0708id": m.group(1).upper(),
            })
        return courses

    @staticmethod
    def parse_score_items(html: str) -> dict[str, str]:
        """解析「项目成绩查询」页：``成绩项目名称 -> 成绩``。

        页面固定 ``#dataList`` 三列；没有表格或没有数据行时返回空 dict
        （表示这门课教务没有录过程分，不是解析失败）。
        """
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html or "", "lxml")
        table = soup.find("table", id="dataList")
        if table is None:
            return {}
        items: dict[str, str] = {}
        for tr in table.find_all("tr")[1:]:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all("td")]
            if len(cells) >= 3 and cells[1]:
                items[cells[1]] = cells[2]
        return items

    def fetch_score_items(self, cj0708id: str,
                          referer: str | None = None) -> ScoreItemResult:
        """取一门课的「平时成绩 / 期末成绩」。

        失败不抛异常，统一放进 ``ScoreItemResult.error``，便于批量补录时
        把失败课程标成「待补充」而不是中断整轮。
        """
        started = time.time()
        cid = str(cj0708id or "").strip()
        if not cid:
            return ScoreItemResult(cj0708id=cid, error="cj0708id 为空")
        try:
            r = self._get(f"{SCORE_ITEM_URL}?cj0708id={quote(cid)}",
                          allow_redirects=True,
                          headers={"Referer": referer or SCORE_URL})
            if self.is_login_page(r.text, r.url):
                raise LoginError("项目成绩页跳到了登录页，登录态已失效")
            if "非法访问" in (r.text or ""):
                raise LoginError("项目成绩接口返回「非法访问」")
            if "dataList" not in (r.text or ""):
                raise LoginError("项目成绩页结构异常（没有 dataList）")
            return ScoreItemResult(cj0708id=cid,
                                   items=self.parse_score_items(r.text),
                                   status=r.status_code)
        except Exception as e:  # noqa: BLE001
            return ScoreItemResult(cj0708id=cid, status=0,
                                   error=f"{type(e).__name__}: {e}")
        finally:
            self.tick("成绩构成-请求", started)

    @staticmethod
    def parse_form_fields(html: str) -> dict[str, str]:
        """解析页面中所有带 name 的 ``<input>``，返回 名称->值。

        证明生成页靠隐藏域把 ``generationid`` / ``manageid`` / ``sqlx_mc``
        交给下载接口，因此不能写死，必须逐次从页面里取。
        """
        fields: dict[str, str] = {}
        for tag in re.findall(r"<input\b[^>]*>", html or "", re.I):
            name = re.search(r'\bname\s*=\s*"([^"]*)"', tag, re.I)
            if not name:
                continue
            value = re.search(r'\bvalue\s*=\s*"([^"]*)"', tag, re.I)
            fields[html_lib.unescape(name.group(1))] = (
                html_lib.unescape(value.group(1)) if value else "")
        return fields

    def load_score_page(self) -> tuple[str, list[str], list[list[str]]]:
        """GET 成绩页并解析，返回 ``(html, 表头, 数据行)``。

        单独抽出来是为了让调用方可以在**登录之后、取成绩页之前**先把 PDF
        的并发任务发出去：成绩页与两份 PDF 互不依赖，三者可以同时跑。
        登录态失效 / 页面没有成绩表都会抛 :class:`LoginError`。
        """
        t_step = time.time()
        r = self._get(SCORE_URL, allow_redirects=True)
        html = r.text
        self.tick("成绩页请求", t_step)
        if self.is_login_page(html, r.url):
            raise LoginError("已登录但成绩页仍是登录页，登录态可能已失效")

        t_step = time.time()
        headers, rows = self.parse_scores(html)
        self.tick("解析成绩表", t_step)
        if not headers:
            raise LoginError("成绩页中未找到成绩表（dataList）")
        return html, headers, rows

    def fetch_scores(self, username: str, password: str, route: str = "auto",
                     cas_password: str | None = None,
                     with_percent: bool = False,
                     with_grade: bool = False,
                     with_pdf: bool | None = None,
                     with_transcript: bool | None = None) -> ScoreResult:
        """登录并抓取成绩（含可选的两种官方 PDF）。

        推荐用新参数名：

        * ``with_percent``  下载**百分制成绩单**（成绩卡，printXscjk）
        * ``with_grade``    下载**等级制成绩单**（主修成绩单，kxzm）

        ``with_pdf`` / ``with_transcript`` 是旧名，仅为兼容保留。
        """
        if with_pdf is not None:
            with_percent = with_percent or with_pdf
        if with_transcript is not None:
            with_grade = with_grade or with_transcript

        t0 = time.time()
        used = self.login(username, password, route=route, cas_password=cas_password)

        html, headers, rows = self.load_score_page()

        result = ScoreResult(username=username, route=used, html=html,
                             headers=headers, rows=rows)
        if with_percent:
            result.percent = self.fetch_percent_pdf()
        if with_grade:
            result.grade = self.fetch_grade_pdf()
        result.elapsed = time.time() - t0
        return result

    # -------------------------------------------------- PDF：百分制成绩单
    def fetch_percent_pdf(self) -> PdfDoc:
        """下载**百分制成绩单**（官方「学生成绩卡」，分数形如 79.2/91）。

        不加密、无签章，字段含学时、学分与百分制分数。
        """
        started = time.time()
        try:
            r = self._get(PERCENT_PDF_URL, retries=PDF_RETRIES,
                          timeout=max(self.timeout, PDF_TIMEOUT),
                          allow_redirects=True,
                          headers={"Referer": SCORE_URL})
            if r.status_code != 200 or not is_pdf(r.content):
                raise LoginError(
                    f"未取到百分制成绩单 PDF（状态码 {r.status_code}, "
                    f"前 20 字节 {r.content[:20]!r}）")
            return PdfDoc(kind="percent", data=r.content, title="百分制成绩单",
                          filename=decode_disposition_filename(
                              r.headers.get("content-disposition", "")))
        finally:
            self.tick("百分制-下载", started)

    # 旧名
    def fetch_score_card_pdf(self) -> PdfDoc:
        """兼容旧名：等同 ``fetch_percent_pdf()``。"""
        return self.fetch_percent_pdf()

    def fetch_score_pdf(self) -> bytes:
        """兼容旧名：只返回百分制成绩单字节。"""
        return self.fetch_percent_pdf().data

    # -------------------------------------------------- PDF：等级制成绩单
    def fetch_grade_pdf(self, page_url: str | None = None,
                        attempts: int = 4) -> PdfDoc:
        """下载**等级制成绩单**（官方「主修成绩单(中文)」，成绩形如 A/B+/P）。

        含学分与绩点，加密且带数字签章。纯 HTTP 复刻原 Selenium 的两步操作：

        1. GET ``kxzm_generation``：页面里带隐藏域 ``generationid``（每次新发）
        2. POST ``kxzmDownload``：带上隐藏域，返回 PDF（``application/x-msdownload``）

        实测服务端偶发「生成页回来但没有 generationid」（连续生成时的临时节流），
        因此这里对第 1 步做小步重试，避免偶发失败。

        返回的字节是**服务端原样文件**（保持加密与签章），要可复制副本请用
        本模块的 ``save_pdf(..., unlock=True)``。
        """
        page_url = page_url or GRADE_PAGE_URL
        attempts = max(1, attempts)
        fields: dict[str, str] = {}
        last_reason = ""

        started = time.time()
        try:
            for attempt in range(attempts):
                r = self._get(page_url, allow_redirects=True,
                              headers={"Referer": LOGIN_PAGE})
                if r.status_code != 200:
                    last_reason = f"证明生成页返回 {r.status_code}"
                elif self.is_login_page(r.text, r.url):
                    raise LoginError("证明生成页跳到了登录页，登录态已失效")
                else:
                    fields = self.parse_form_fields(r.text)
                    # 按钮字段不参与提交，去掉更干净
                    for btn in ("yl", "xz"):
                        fields.pop(btn, None)
                    if fields.get("generationid"):
                        break
                    last_reason = (f"生成页 {len(r.text)} 字节但没有 generationid"
                                   f"（可能无下载权限、页面改版或服务端临时节流）")
                if attempt < attempts - 1:
                    logger.warning("[PDF ] %s（第 %d/%d 次），%.1fs 后重试",
                                   last_reason, attempt + 1, attempts, attempt + 1.0)
                    time.sleep(1.0 * (attempt + 1))
        finally:
            self.tick("等级制-生成页", started)

        if not fields.get("generationid"):
            raise LoginError(last_reason or "证明生成页未返回 generationid")

        started = time.time()
        try:
            r2 = self._post(GRADE_DOWNLOAD_URL, data=fields,
                            timeout=max(self.timeout, PDF_TIMEOUT),
                            retries=PDF_RETRIES,
                            allow_redirects=True,
                            headers={"Referer": page_url, "Origin": JW_BASE,
                                     "Accept": "application/pdf,application/octet-stream,*/*"})
            if not is_pdf(r2.content):
                snippet = (r2.text or "")[:200].replace("\n", " ")
                raise LoginError(
                    f"下载接口未返回 PDF（状态码 {r2.status_code}, "
                    f"Content-Type={r2.headers.get('content-type')}, 正文 {snippet!r}）")
        finally:
            self.tick("等级制-下载", started)

        title = fields.get("sqlx_mc") or "等级制成绩单"
        filename = decode_disposition_filename(r2.headers.get("content-disposition", ""))
        logger.info("[PDF ] %s 等级制成绩单已取到 %d 字节（generationid=%s）",
                    self.logged_in_user, len(r2.content), fields["generationid"])
        return PdfDoc(kind="grade", data=r2.content, title=title,
                      filename=filename)

    # 旧名
    def fetch_transcript_pdf(self, page_url: str | None = None,
                             attempts: int = 4) -> PdfDoc:
        """兼容旧名：等同 ``fetch_grade_pdf()``。"""
        return self.fetch_grade_pdf(page_url=page_url, attempts=attempts)

