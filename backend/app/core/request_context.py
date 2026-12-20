"""请求来源信息：客户端 IP 与 User-Agent。

客户端 IP 只取 request.client.host。部署在反向代理后面时，由 uvicorn 的 --proxy-headers 与
--forwarded-allow-ips=<代理地址> 按可信代理改写它；最外层 nginx 用
`proxy_set_header X-Forwarded-For $remote_addr;` 覆盖而不是追加。
应用代码不自己解析 X-Forwarded-For：最左边的值可以被客户端伪造。
"""

from __future__ import annotations

import logging

from starlette.requests import HTTPConnection
from starlette.types import Scope

USER_AGENT_MAX_LENGTH = 256
# 日志里只留来源声明的前一段，头部内容由客户端控制
FORWARDED_LOG_MAX_LENGTH = 64

logger = logging.getLogger(__name__)


class _Once:
    """进程内只提醒一次；用实例属性而不是 global，避免每个请求都写日志。"""

    __slots__ = ("done",)

    def __init__(self) -> None:
        self.done = False


_FORWARDED_IGNORED = _Once()


def client_ip(conn: HTTPConnection) -> str | None:
    return conn.client.host if conn.client else None


def warn_if_forwarded_ignored(scope: Scope) -> None:
    """请求带着 X-Forwarded-For，来源却没被改写成它：代理不在 FORWARDED_ALLOW_IPS 里，提醒一次。

    nginx 用 $remote_addr 覆盖这个头，经代理的请求都带它；
    uvicorn 信任代理时会把 client 改写成它的值。
    两者对不上时，审计 IP、会话 IP 和按 IP 的登录限流都会落在代理自己的地址上。
    """
    if _FORWARDED_IGNORED.done:
        return
    headers = scope.get("headers", [])
    forwarded = next((value for key, value in headers if key == b"x-forwarded-for"), None)
    client = scope.get("client")
    if forwarded is None or not client:
        return
    claimed = forwarded.decode("latin-1").split(",")[0].strip()[:FORWARDED_LOG_MAX_LENGTH]
    if claimed and claimed != client[0]:
        _FORWARDED_IGNORED.done = True
        logger.warning(
            "收到 X-Forwarded-For=%r，但来源 %r 不在 FORWARDED_ALLOW_IPS 里，没被采信：客户端 IP "
            "会记成代理地址，请把反向代理的地址或网段加进 FORWARDED_ALLOW_IPS",
            claimed,
            client[0],
        )


def user_agent(conn: HTTPConnection) -> str | None:
    raw = conn.headers.get("user-agent")
    return raw[:USER_AGENT_MAX_LENGTH] if raw else None
