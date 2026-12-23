"""发给 executor 的技能脚本请求（docs/design/store-v1.md 8.1、8.2）。

制品、配置、密钥、出网和限额的写法同从仓库装的函数包（function_requests.py）。跑哪个脚本写它在技能
目录下的路径，参数是命令行参数，另带工作区的快照；entry、arguments_json 用不上，留空。脚本没有 ctx，
executor 把配置和密钥都按属性名转大写放进环境变量。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_SCRIPT,
    ISOLATION_SANDBOX,
    ExecuteRequest,
    ExecutionLimits,
)
from app.toolhub.execution.function_requests import encode_object
from app.toolhub.executor.client import over_request_limit
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.function_rules import env_name

__all__ = ["ScriptCode", "ScriptInvocation", "script_request"]

_CONFIG_NOT_JSON = "技能的配置转不成 JSON"
_TOO_LARGE = "参数和配置合计超过 1 MiB"


@dataclass(frozen=True, slots=True)
class ScriptCode:
    """技能包里的一个脚本和它的限制。"""

    archive: bytes = field(repr=False)
    sha256: str  # archive 的，executor 收到后再核对一遍
    path: str  # 技能目录下的相对路径，如 scripts/publish.py
    runtime: str  # 运行环境，如 python-3.13
    memory_mb: int
    allowed_domains: tuple[str, ...]  # 为空就完全断网


@dataclass(frozen=True, slots=True)
class ScriptInvocation:
    """一次运行的参数、配置、密钥和工作区。"""

    args: tuple[str, ...] = field(repr=False)
    timeout_ms: int
    request_id: str  # 幂等键，脚本从环境变量读
    run_id: str  # 只用于日志
    config: Mapping[str, Any]
    secrets: Mapping[str, str] = field(repr=False)  # {配置项名: 值}
    workspace: bytes = field(repr=False)  # 快照；会话的第一次为空


def script_request(
    code: ScriptCode, invocation: ScriptInvocation
) -> ExecuteRequest | ExecutorFailure:
    config = encode_object(invocation.config)
    if config is None:
        return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, _CONFIG_NOT_JSON)
    request = ExecuteRequest(
        request_id=invocation.request_id,
        run_id=invocation.run_id,
        kind=EXECUTION_KIND_SCRIPT,
        isolation=ISOLATION_SANDBOX,
        config_json=config,
        secrets={env_name(name): value for name, value in invocation.secrets.items()},
        allowed_domains=list(code.allowed_domains),
        limits=ExecutionLimits(timeout_ms=invocation.timeout_ms, memory_mb=code.memory_mb),
        package=code.archive,
        package_sha256=code.sha256,
        runtime=code.runtime,
        script=code.path,
        args=list(invocation.args),
        workspace=invocation.workspace,
    )
    if over_request_limit(request):
        return ExecutorFailure(ExecutorCode.RESOURCE_LIMIT, _TOO_LARGE)
    return request
