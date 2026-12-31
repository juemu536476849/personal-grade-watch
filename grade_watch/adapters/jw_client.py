"""中国农业大学教务系统（强智）单人成绩抓取适配器。

复用旧版 ``程序/jw_client.py`` 的核心客户端（已移植为 ``cau_client.py``），
保留其全部主要能力：直登 / CAS 自动路由、成绩构成（平时/期末）、
百分制与等级制两份官方 PDF、CSV 与成绩页归档。
"""
from __future__ import annotations

import csv
import io
import logging
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from .. import cau_client

log = logging.getLogger(__name__)

ARTIFACTS = {
    "csv": "成绩数据.csv",
    "html": "成绩页面.html",
    "percent": "成绩单_百分制.pdf",
    "grade": "成绩单_等级制.pdf",
}
DISPLAY_EXTRA = ("平时成绩", "期末成绩", "构成状态")
STATUS_OK = "已获取"
STATUS_EMPTY = "无明细"
STATUS_PENDING = "待补充"


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _atomic_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    _atomic_write(path, text.encode(encoding))


def _index_headers(headers: list[str]) -> dict[str, int]:
    clean = [h.replace("\xa0", " ").strip() for h in headers]
    aliases = {
        "term": ("开课学期", "学年学期", "学期"),
        "code": ("课程编号", "课程代码", "课程号"),
        "name": ("课程名称", "课程名"),
        "credits": ("学分",),
        "score": ("成绩", "总评成绩", "总成绩", "总评"),
    }
    result = {}
    for key, names in aliases.items():
        for name in names:
            if name in clean:
                result[key] = clean.index(name)
                break
    missing = [k for k in ("term", "code", "name", "score") if k not in result]
    if missing:
        raise ValueError("成绩表表头与农大教务系统不一致，已拒绝本次结果")
    return result


def _cell(row: list[str], index: int) -> str:
    return row[index].replace("\xa0", " ").strip() if 0 <= index < len(row) else ""


def _key(term: str, code: str, name: str) -> tuple[str, str, str]:
    return (term, code, name)


def _previous_map(rows) -> dict[tuple[str, str, str], dict]:
    result = {}
    for row in rows or []:
        if isinstance(row, dict) and all(k in row for k in ("term", "code", "name")):
            result[_key(row["term"], row["code"], row["name"])] = row
    return result


def fetch(config: dict) -> list[dict]:
    """登录农大教务、抓取成绩与构成，并归档 CSV/HTML/PDF。

    配置：username、password、route(auto/direct/cas)、proxy；
    引擎还会传入 _output_dir、_previous_rows（上一轮成绩，用于成绩构成缓存）。
    """
    username = str(config.get("username") or "").strip()
    password = config.get("password") or ""
    route = config.get("route") or "auto"
    proxy = (config.get("proxy") or "").strip() or None
    output_dir = config.get("_output_dir")
    previous = _previous_map(config.get("_previous_rows"))

    if not username or not password:
        raise ValueError("请先在设置中填写教务账号和密码")

    client = cau_client.CrawlerClient(timeout=30, retries=3, proxy=proxy)
    pool = None
    pdf_futures = {}
    try:
        client.login(username, password, route=route)

        # 与旧版一致：PDF 与成绩页并行（各自克隆已登录会话，避免共享 Session）。
        if output_dir:
            out = Path(output_dir)
            out.mkdir(parents=True, exist_ok=True)
            pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cau-pdf")

            def _download(kind: str) -> bytes:
                worker = client.clone()
                try:
                    doc = (worker.fetch_percent_pdf() if kind == "percent"
                           else worker.fetch_grade_pdf())
                    return doc.data
                finally:
                    worker.close()

            for kind in ("percent", "grade"):
                pdf_futures[kind] = pool.submit(_download, kind)

        html, headers, raw_rows = client.load_score_page()
        columns = _index_headers(headers)
        courses = client.parse_score_courses(html)
        by_key = {_key(c["term"], c["code"], c["name"]): c for c in courses}

        records: list[dict] = []
        seen = set()
        for raw in raw_rows:
            term = _cell(raw, columns["term"])
            code = _cell(raw, columns["code"])
            name = _cell(raw, columns["name"])
            score = _cell(raw, columns["score"])
            credits = _cell(raw, columns["credits"]) if "credits" in columns else ""
            if not name or not score:
                continue
            key = _key(term, code, name)
            if not term or key in seen:
                raise ValueError("成绩表中存在重复或缺少学期的行，已拒绝本次结果")
            seen.add(key)

            old = previous.get(key) or {}
            usual = str(old.get("usual") or "")
            final = str(old.get("final") or "")
            status = str(old.get("status") or "")
            course = by_key.get(key)
            if course is None:
                status = STATUS_EMPTY
            else:
                cache_valid = (
                    old.get("score") == score
                    and status in (STATUS_OK, STATUS_EMPTY)
                    and (status != STATUS_OK or usual or final)
                )
                if not cache_valid:
                    item = client.fetch_score_items(course["cj0708id"])
                    if item.error:
                        status = STATUS_PENDING
                    elif item.has_items:
                        usual = item.items.get("平时成绩", "") or ""
                        final = item.items.get("期末成绩", "") or ""
                        status = STATUS_OK
                    else:
                        usual, final = "", ""
                        status = STATUS_EMPTY
            records.append({
                "term": term, "code": code, "name": name,
                "score": score, "credits": credits,
                "usual": usual, "final": final, "status": status,
            })

        if not records:
            raise ValueError("教务系统没有返回任何成绩记录")

        if output_dir:
            out = Path(output_dir)
            _write_csv(out / ARTIFACTS["csv"], headers, raw_rows, records)
            _atomic_text(out / ARTIFACTS["html"], html)
            for kind, future in pdf_futures.items():
                filename = ARTIFACTS[kind]
                try:
                    data = future.result(timeout=240)
                    _atomic_write(out / filename, data)
                except Exception as exc:  # noqa: BLE001
                    log.warning("成绩单 %s 下载失败: %s", kind, exc)
            pool.shutdown(wait=True, cancel_futures=True)
            pool = None

        return records
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        client.close()


def _write_csv(path: Path, headers: list[str], raw_rows: list[list[str]],
               records: list[dict]) -> None:
    """复刻旧版输出：原表头（去掉构成三列）+ 平时/期末/构成状态三列。"""
    clean_headers = [h.replace("\xa0", " ").strip() for h in headers]
    keep = [(i, h) for i, h in enumerate(clean_headers) if h not in DISPLAY_EXTRA]
    extra_start = len(keep)
    out_headers = [h for _, h in keep] + list(DISPLAY_EXTRA)
    columns = _index_headers(headers)
    composition = {_key(r["term"], r["code"], r["name"]): r for r in records}
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(out_headers)
    for raw in raw_rows:
        row = [raw[i].replace("\xa0", " ").strip() if i < len(raw) else ""
               for i, _ in keep]
        term = _cell(raw, columns["term"])
        code = _cell(raw, columns["code"])
        name = _cell(raw, columns["name"])
        record = composition.get(_key(term, code, name))
        if record is None:
            writer.writerow(row + ["", "", ""])
        else:
            writer.writerow(row + [record["usual"], record["final"], record["status"]])
    _atomic_text(path, buf.getvalue(), "utf-8-sig")
