"""面向已授权账号的 HTTP 成绩列表适配器；CSV 和演示源由上层处理。"""
from .jw_client import fetch_http


def fetch(config: dict) -> list[dict]:
    """按 HTTP 源的配置读取总成绩列表。"""
    if config.get("source") != "http":
        raise ValueError("此适配器只处理 HTTP 成绩源")
    return fetch_http(config)


__all__ = ["fetch"]
