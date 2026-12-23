"""校验过的一次执行，以及交给运行器的那一行请求（5.4）。

请求是一行 JSON，以 \\n 结尾，紧凑、保留非 ASCII（UTF-8），不超过 REQUEST_MAX_BYTES（含换行）。
limits 的后三项是 executor 的固定值，按 runner.protocol 的常量填，不由平台传。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.jsonsafe import dumps_compact
from runner.protocol import (
    OUTPUT_MAX_BYTES,
    PROTOCOL_VERSION,
    STREAM_PREVIEW_BYTES,
    STREAM_TOTAL_MAX_BYTES,
    RunnerKind,
    RunnerRequest,
)

LINE_END = b"\n"


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    """validation.py 的产物。源码、参数、配置、密钥都不进 repr，免得被日志带出去。"""

    request_id: str
    run_id: str
    kind: RunnerKind
    isolation: int  # executor_pb2.Isolation 的值
    entry: str
    allowed_domains: tuple[str, ...]
    timeout_ms: int
    tier_mb: int  # 不小于请求的内存的最小资源档
    source: str = field(repr=False)
    arguments: dict[str, object] = field(repr=False)
    config: dict[str, object] = field(repr=False)
    secrets: dict[str, str] = field(repr=False)
    line: bytes = field(default=b"", repr=False)  # 交给运行器的那一行


def runner_request(plan: ExecutionPlan, *, env: Mapping[str, str]) -> RunnerRequest:
    return {
        "v": PROTOCOL_VERSION,
        "kind": plan.kind,
        "source": plan.source,
        "entry": plan.entry,
        "arguments": plan.arguments,
        "config": plan.config,
        "idempotency_key": plan.request_id,
        "env": dict(env),
        "limits": {
            "timeout_ms": plan.timeout_ms,
            "memory_mb": plan.tier_mb,
            "output_bytes": OUTPUT_MAX_BYTES,
            "stream_bytes": STREAM_PREVIEW_BYTES,
            "stream_total_bytes": STREAM_TOTAL_MAX_BYTES,
        },
    }


def encode_line(request: RunnerRequest) -> bytes:
    """一行 JSON 加换行。值里有 NaN 时抛 ValueError，有孤立代理项时抛 UnicodeEncodeError。"""
    return dumps_compact(request) + LINE_END
