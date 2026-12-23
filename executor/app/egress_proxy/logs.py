"""代理的日志（docs/design/executor-v1.md 6.2）：每个隧道结束时一行。

字段只有执行 ID、主机、端口、上下行字节数、耗时和结果，都是校验过的值：
主机名不合规（比如带了 user:pass@）时记 "-"；不记令牌、Proxy-Authorization 和令牌的哈希。
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

# 结果分类：日志里的 result
OK = "ok"
BAD_REQUEST = "bad_request"
HEAD_TIMEOUT = "head_timeout"
AUTH_FAILED = "auth_failed"
DENIED_METHOD = "denied_method"
DENIED_PORT = "denied_port"
DENIED_IP_LITERAL = "denied_ip_literal"
DENIED_DOMAIN = "denied_domain"
DENIED_ADDRESS = "denied_address"
LIMIT_TUNNELS = "limit_tunnels"  # 这个令牌同时开着的隧道到了上限
LIMIT_BYTES = "limit_bytes"  # 这个令牌的流量用完了
LIMIT_TOTAL = "limit_total"  # 全局隧道到了上限
RESOLVE_FAILED = "resolve_failed"
CONNECT_FAILED = "connect_failed"
IDLE = "idle"
REVOKED = "revoked"
REPLACED = "replaced"  # 同一个执行重新登记，旧令牌作废
EXPIRED = "expired"
SHUTDOWN = "shutdown"
ERROR = "error"

FIELDS_ATTR = "fields"
MS_PER_SECOND = 1000
LOGGABLE_HOST = re.compile(r"[a-z0-9.:\[\]%_-]{1,253}")
NO_VALUE = "-"

tunnel_logger = logging.getLogger("app.egress_proxy.tunnel")


def loggable_host(host: str) -> str:
    """只记由主机名和 IP 字面量的字符组成的值，其余记 "-"。"""
    return host if LOGGABLE_HOST.fullmatch(host) else NO_VALUE


@dataclass(slots=True)
class TunnelRecord:
    """一个沙箱连接从读请求头到关掉的记录。"""

    execution_id: str = NO_VALUE
    host: str = NO_VALUE
    port: int = 0
    bytes_up: int = 0  # 沙箱到目标
    bytes_down: int = 0  # 目标到沙箱
    result: str = ERROR
    started: float = field(default_factory=time.monotonic)

    def fields(self) -> dict[str, object]:
        duration_ms = round((time.monotonic() - self.started) * MS_PER_SECOND)
        return {
            "execution_id": self.execution_id,
            "host": self.host,
            "port": self.port,
            "bytes_up": self.bytes_up,
            "bytes_down": self.bytes_down,
            "duration_ms": duration_ms,
            "result": self.result,
        }


def log_tunnel(record: TunnelRecord) -> None:
    tunnel_logger.info("隧道结束", extra={FIELDS_ATTR: record.fields()})


def _fields(record: logging.LogRecord) -> dict[str, object]:
    fields = getattr(record, FIELDS_ATTR, None)
    return fields if isinstance(fields, dict) else {}


class TextFormatter(logging.Formatter):
    """一行文本，字段写成 key=value 跟在消息后面。"""

    def __init__(self) -> None:
        super().__init__("%(asctime)s %(levelname)-5s [%(name)s] %(message)s")

    def formatMessage(self, record: logging.LogRecord) -> str:
        pairs = "".join(f" {key}={value}" for key, value in _fields(record).items())
        return super().formatMessage(record) + pairs


class JsonFormatter(logging.Formatter):
    """一行 JSON，字段并进顶层。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(_fields(record))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str, *, json_output: bool) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if json_output else TextFormatter())
    logging.basicConfig(level=level, handlers=[handler], force=True)
