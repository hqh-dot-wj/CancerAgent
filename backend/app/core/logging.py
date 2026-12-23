"""结构化日志、全链路上下文（request_id / trace_id / actor_id）与密钥脱敏。

对齐 docs/architecture.md 第 8.6 & 13 章：
- 每条日志自动附加 request_id、actor_id 与当前 OpenTelemetry trace_id / span_id；
- 自己的代码用 extra= 给的字段（对象键、工具 id、错误原因）一起输出，值也脱敏；
- 生产环境输出单行 JSON 便于 Fluentbit / Loki / ELK 采集；
- 支持注册已知敏感密钥列表，输出前自动掩码脱敏。
"""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from collections.abc import Iterable
from datetime import UTC, datetime

from opentelemetry import trace

from app.core.crypto import redact_text, redact_value

# 只留 WARNING 以上的第三方日志：httpx、httpx2 在 INFO 记完整的请求地址，
# MCP SDK 在 DEBUG 记服务地址，地址里可能有密钥（toolhub-v1.md 4.1）
NOISY_LOGGERS = ("botocore", "urllib3", "httpx", "httpcore", "httpx2", "httpcore2", "mcp")

# 只输出这些代码给的 extra。第三方库的不输出：Celery 放的是任务的参数和返回值
OWN_LOGGERS = ("app.", "worker.")
_RECORD_ATTRIBUTES = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
actor_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("actor_id", default="")


def _current_trace_fields() -> tuple[str, str]:
    span = trace.get_current_span()
    ctx = span.get_span_context()
    if ctx and ctx.is_valid:
        return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    return "", ""


def _extra_fields(record: logging.LogRecord) -> dict[str, object]:
    if not record.name.startswith(OWN_LOGGERS):
        return {}
    return {name: value for name, value in vars(record).items() if name not in _RECORD_ATTRIBUTES}


class JsonFormatter(logging.Formatter):
    """生产环境单行 JSON 日志格式化器（自动注入上下文并脱敏）。"""

    def __init__(self, *, known_secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._known_secrets = tuple(s for s in known_secrets if s and len(s) >= 6)

    def format(self, record: logging.LogRecord) -> str:
        trace_id, span_id = _current_trace_fields()
        message = redact_text(record.getMessage(), self._known_secrets)
        payload: dict[str, object] = {
            **redact_value(_extra_fields(record), known_secrets=self._known_secrets),
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        req_id = request_id_var.get()
        if req_id:
            payload["request_id"] = req_id
        actor_id = actor_id_var.get()
        if actor_id:
            payload["actor_id"] = actor_id
        if trace_id:
            payload["trace_id"] = trace_id
            payload["span_id"] = span_id
        if record.exc_info:
            payload["exception"] = redact_text(
                self.formatException(record.exc_info),
                self._known_secrets,
            )
        return json.dumps(payload, ensure_ascii=False, default=str)


class ReadableFormatter(logging.Formatter):
    """开发环境人类可读格式化器（同样附加 request_id 与脱敏）。"""

    def __init__(self, *, known_secrets: Iterable[str] = ()) -> None:
        super().__init__("%(asctime)s %(levelname)-5s [%(name)s] %(message)s")
        self._known_secrets = tuple(s for s in known_secrets if s and len(s) >= 6)

    def formatMessage(self, record: logging.LogRecord) -> str:
        pairs = [f"{name}={value}" for name, value in _extra_fields(record).items()]
        return " ".join([super().formatMessage(record), *pairs])

    def format(self, record: logging.LogRecord) -> str:
        req_id = request_id_var.get()
        prefix = f"[req={req_id}] " if req_id else ""
        rendered = prefix + super().format(record)
        return redact_text(rendered, self._known_secrets)


def configure_logging(
    level: str = "INFO",
    *,
    json_output: bool = False,
    known_secrets: Iterable[str] = (),
) -> None:
    """初始化平台根日志记录器并抑制第三方高频噪音日志。"""
    handler = logging.StreamHandler(sys.stdout)
    if json_output:
        handler.setFormatter(JsonFormatter(known_secrets=known_secrets))
    else:
        handler.setFormatter(ReadableFormatter(known_secrets=known_secrets))

    logging.basicConfig(level=level.upper(), handlers=[handler], force=True)
    for noisy in NOISY_LOGGERS:
        logging.getLogger(noisy).setLevel(logging.WARNING)
