"""Offline source checks, local snapshots and safe user-facing diagnostics."""
import csv
import io
from pathlib import Path


_LABELS = {'csv': '本地 CSV', 'demo': '演示数据（非真实成绩）',
           'direct': '教务系统 · 直接登录', 'cas': '教务系统 · CAS 认证', 'session': '教务系统 · 授权会话'}


def source_label(cfg):
    return _LABELS[cfg['route'] if cfg['source'] == 'http' else cfg['source']]


def configured(cfg):
    """Check completeness only. Do not touch files or the network during polling."""
    if cfg['source'] == 'demo':
        return True
    if cfg['source'] == 'csv':
        return Path(cfg['csv_path']).suffix.lower() == '.csv'
    from .adapters.jw_client import _bound_cookie, _cas_service, _origin
    try:
        grade_origin = _origin(cfg['grade_url'])
        if cfg['route'] == 'session':
            _bound_cookie(cfg, grade_origin)
        else:
            if not cfg['username'].strip() or not cfg['password'].strip():
                return False
            if cfg['route'] == 'cas':
                _origin(cfg['cas_url'])
                _cas_service(cfg, cfg['cas_url'], grade_origin)
            else:
                _origin(cfg['login_url'])
    except ValueError:
        return False
    return True


def demo_rows(updated=False):
    # Derive the second snapshot from the committed baseline, not a poll counter.
    courses = [('数据结构', '91' if updated else '85', '4'), ('高等数学', '87', '5'),
               ('大学英语', '93', '3'), ('计算机网络', '82', '3.5'), ('体育与健康', '优秀', '1')]
    return [dict(term='演示学期', code=f'DEMO-{i:02}', name=name + '（非真实成绩）', score=score, credits=credits)
            for i, (name, score, credits) in enumerate(courses, 1)]


class _MissingCSV(ValueError):
    pass


class _OversizedCSV(ValueError):
    pass


def read_csv(path):
    path = Path(path).expanduser()
    limit = 8 * 1024 * 1024
    if path.suffix.lower() != '.csv' or not path.is_file():
        raise _MissingCSV('请选择存在的 CSV 文件')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise _OversizedCSV('CSV 文件超过 8 MB')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        if data.startswith(b'\xef\xbb\xbf'):
            raise
        text = data.decode('gb18030')
    reader = csv.DictReader(io.StringIO(text, newline=''), strict=True)
    rows = []
    for row in reader:
        if None in row or None in row.values() or len(rows) >= 10000:
            raise csv.Error('CSV 列数不一致或记录过多')
        rows.append(row)
    return rows


def failure_message(exc, source):
    """Map exceptions to fixed text only: URLs, file paths and credentials are private."""
    if source == 'csv':
        if isinstance(exc, UnicodeError):
            return 'CSV 编码无法识别，请另存为 UTF-8 或 GB18030 后重试'
        if isinstance(exc, (OSError, _MissingCSV)):
            return '无法读取 CSV 文件，请检查文件路径和读取权限'
        if isinstance(exc, _OversizedCSV):
            return 'CSV 文件超过 8 MB，请缩减文件后重试'
        return 'CSV 数据无效，请检查课程名称、成绩、重复课程及各行列数，最多支持一万条记录'
    if source == 'http':
        detail = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ''
        if isinstance(exc, ImportError) or '适配器缺少' in detail:
            return '缺少教务系统组件，请安装项目依赖后重试'
        if isinstance(exc, OSError) or 'HTTPS 请求失败' in detail:
            return '无法连接教务系统，请检查网络、代理和证书后重试'
        if '跳转' in detail or '回调' in detail:
            return '登录跳转或回调未通过验证，请核对登录地址和成绩页来源'
        if any(word in detail for word in ('登录', '认证', '会话', 'CAS', '验证码', 'Cookie')):
            return '登录未完成，请核对账号和登录方式；如需验证，请手动登录后更新授权会话'
        if isinstance(exc, ValueError):
            return '未取得完整成绩表，请核对总成绩页地址、表头及课程记录'
        return '教务系统未返回有效结果，请检查网络、成绩页地址及登录状态'
    return '未取得有效演示成绩，请重新选择演示来源后重试'
