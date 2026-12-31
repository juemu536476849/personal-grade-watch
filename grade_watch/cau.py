"""农大教务系统的配置判断与安全错误提示（不回显账号或底层敏感信息）。"""
from .cau_client import LoginError


def configured(cfg):
    return bool(cfg.get('username') and cfg.get('password'))


def failure_message(exc):
    text = str(exc) or ''
    low = text.lower()
    if isinstance(exc, TimeoutError) or 'timeout' in low or 'timed out' in low:
        return '连接教务系统超时，请检查网络或 VPN 代理'
    if isinstance(exc, LoginError):
        if '用户名或密码' in text:
            return '教务账号或密码不正确'
        if 'CAS' in text or '统一身份' in text or 'ticket' in low or 'rsa' in low:
            return '统一身份认证登录失败，请检查密码或把登录方式改为“自动”'
        if '登录页' in text:
            return '登录未成功，请检查账号、密码或登录方式'
        if '成绩表' in text or 'dataList' in text:
            return '教务系统未返回成绩表，请稍后重试'
    if 'proxy' in low or 'resolve' in low or 'connection' in low or 'connect' in low or 'curl' in low:
        return '无法连接教务系统，请检查校内网络或 VPN 代理'
    if '表头' in text or '重复' in text or '缺少学期' in text:
        return '成绩表结构异常，已拒绝本次结果并保留原成绩'
    if '密码' in text:
        return '教务账号或密码不正确'
    return '教务系统抓取失败，请稍后重试；如持续失败请检查账号、密码或 VPN 代理'
