"""发给 executor 的函数请求（docs/design/executor-v1.md 10.3、10.5，store-v1.md 8.1、第 9 节）。

FunctionCode 是跑什么，FunctionInvocation 是这一次怎么跑。代码二选一：
- 后台编写的函数工具是单文件源码，入口固定是 main；
- 从仓库装的函数包是制品加入口（PackagedCode），入口写成 模块:函数，请求里的 source 为空。

组请求时就知道跑不成的给出 ExecutorFailure，不发：
- 超时不到 1 ms：TIMEOUT；
- 参数、配置转不成 JSON（NaN、孤立的代理字符、不是 JSON 的值）：EXECUTOR_ERROR；
- 超过 executor 的请求体上限（executor/client.py 的 over_request_limit）：RESOURCE_LIMIT。

密钥的键用 function_rules.env_name 转成大写。arguments_json、config_json 总是对象，没有配置时是 {}。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_ANALYZE,
    EXECUTION_KIND_FUNCTION,
    ISOLATION_SANDBOX,
    ExecuteRequest,
    ExecutionLimits,
)
from app.toolhub.executor.client import over_request_limit
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.function_rules import env_name
from app.toolhub.function_tables import FUNCTION_MEMORY_DEFAULT_MB

__all__ = [
    "ANALYZE_MEMORY_MB",
    "FUNCTION_ENTRY",
    "FunctionCode",
    "FunctionInvocation",
    "PackagedCode",
    "analyze_request",
    "encode_object",
    "run_request",
]

FUNCTION_ENTRY = "main"
ANALYZE_MEMORY_MB = FUNCTION_MEMORY_DEFAULT_MB
_EMPTY_OBJECT = b"{}"
_NO_TIME_LEFT = "剩余时间不够执行函数"
_ARGUMENTS_NOT_JSON = "函数的参数转不成 JSON"
_CONFIG_NOT_JSON = "函数的配置转不成 JSON"
_TOO_LARGE = "代码、参数和配置合计超过 1 MiB"
# 制品最多 8 MiB，离带包的 32 MiB 还远：带包还超限的，只能是参数和配置
_VALUES_TOO_LARGE = "参数和配置合计超过 1 MiB"


@dataclass(frozen=True, slots=True)
class PackagedCode:
    """函数包里的一个函数。"""

    archive: bytes = field(repr=False)
    sha256: str  # archive 的，executor 收到后再核对一遍
    entry: str  # 模块:函数
    runtime: str  # 运行环境，如 python-3.13


@dataclass(frozen=True, slots=True)
class FunctionCode:
    """要跑的代码和它的限制。source 是单文件源码，或者包里的函数。"""

    source: str | PackagedCode
    memory_mb: int
    allowed_domains: tuple[str, ...] = ()  # 为空就完全断网
    output_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class FunctionInvocation:
    """一次调用的参数、配置和密钥。"""

    arguments: Mapping[str, Any]
    timeout_ms: int
    request_id: str  # 幂等键：调用时取 ctx.idempotency_key，试运行时新生成；用户代码从 ctx 读
    config: Mapping[str, Any] = field(default_factory=dict)  # 非密钥配置，用户代码从 ctx.config 读
    # {配置项名: 值}；沙箱里的环境变量名是配置项名转大写（function_rules.env_name）
    secrets: Mapping[str, str] = field(default_factory=dict, repr=False)
    run_id: str = ""  # 只用于日志；试运行为空


def encode_object(value: Mapping[str, Any]) -> bytes | None:
    """参数、配置转成的 JSON 对象（UTF-8）；有 NaN、孤立的代理字符或不是 JSON 的值时为 None。"""
    try:
        return json.dumps(dict(value), ensure_ascii=False, allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        return None


def _within_limit(request: ExecuteRequest) -> ExecuteRequest | ExecutorFailure:
    if not over_request_limit(request):
        return request
    message = _VALUES_TOO_LARGE if request.package else _TOO_LARGE
    return ExecutorFailure(ExecutorCode.RESOURCE_LIMIT, message)


def _code_fields(source: str | PackagedCode) -> dict[str, Any]:
    if isinstance(source, str):
        return {"source": source, "entry": FUNCTION_ENTRY}
    return {
        "package": source.archive,
        "package_sha256": source.sha256,
        "entry": source.entry,
        "runtime": source.runtime,
    }


def run_request(
    code: FunctionCode, invocation: FunctionInvocation
) -> ExecuteRequest | ExecutorFailure:
    """FUNCTION 的请求。"""
    if invocation.timeout_ms < 1:
        return ExecutorFailure(ExecutorCode.TIMEOUT, _NO_TIME_LEFT)
    arguments = encode_object(invocation.arguments)
    if arguments is None:
        return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _ARGUMENTS_NOT_JSON)
    config = encode_object(invocation.config)
    if config is None:
        return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _CONFIG_NOT_JSON)
    request = ExecuteRequest(
        request_id=invocation.request_id,
        run_id=invocation.run_id,
        kind=EXECUTION_KIND_FUNCTION,
        isolation=ISOLATION_SANDBOX,
        arguments_json=arguments,
        config_json=config,
        secrets={env_name(name): value for name, value in invocation.secrets.items()},
        allowed_domains=list(code.allowed_domains),
        limits=ExecutionLimits(timeout_ms=invocation.timeout_ms, memory_mb=code.memory_mb),
        **_code_fields(code.source),
    )
    return _within_limit(request)


def analyze_request(
    source: str, *, request_id: str, timeout_ms: int
) -> ExecuteRequest | ExecutorFailure:
    """ANALYZE 的请求：断网，不带密钥和配置，arguments 是 {}。"""
    if timeout_ms < 1:
        return ExecutorFailure(ExecutorCode.TIMEOUT, _NO_TIME_LEFT)
    request = ExecuteRequest(
        request_id=request_id,
        kind=EXECUTION_KIND_ANALYZE,
        isolation=ISOLATION_SANDBOX,
        source=source,
        entry=FUNCTION_ENTRY,
        arguments_json=_EMPTY_OBJECT,
        limits=ExecutionLimits(timeout_ms=timeout_ms, memory_mb=ANALYZE_MEMORY_MB),
    )
    return _within_limit(request)
