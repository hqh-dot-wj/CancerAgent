"""executor 的错误码，和没拿到 ExecuteResponse 时的映射（docs/design/executor-v1.md 5.7、8.2，
store-v1.md 8.1）。

CodeCallResult.error_code 用的就是这一套：executor 判定的照原样（5.7 的表），平台这边判定的映射到
同一套里，runtime 再按 8.4 换成运行错误码（runtime/nodes/code.py）。平台这边判定的：

- 连不上（建连失败、建连超时、等连接超时）、请求没写完、408（executor 没有按时收完请求体）、503：
  SANDBOX_ERROR，可重试。用户代码还没开始跑，要不要重来由节点的错误策略决定；客户端自己不重试；
- 请求发出去以后读超时（executor 在截止时间加 3 秒会自己杀掉容器并返回，客户端多等 2 秒）：TIMEOUT；
- 413：RESOURCE_LIMIT，代码和输入合计超过 executor 的请求体上限；
- 其余：EXECUTOR_ERROR，不可重试。包括别的 4xx、5xx，响应解不开、超过上限，以及请求发出去以后
  连接断了：executor 可能已经跑过用户代码（同 RUNNER_ERROR）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import httpx

__all__ = [
    "RETRYABLE",
    "ExecutorCode",
    "ExecutorFailure",
    "failure_of_error",
    "failure_of_status",
]


class ExecutorCode(StrEnum):
    """5.7 和 store-v1.md 8.1 的错误码，加上平台这边判定的 EXECUTOR_ERROR。"""

    CODE_ERROR = "CODE_ERROR"
    TIMEOUT = "TIMEOUT"
    MEMORY_LIMIT = "MEMORY_LIMIT"
    RESOURCE_LIMIT = "RESOURCE_LIMIT"
    OUTPUT_TOO_LARGE = "OUTPUT_TOO_LARGE"
    OUTPUT_INVALID = "OUTPUT_INVALID"
    SANDBOX_BUSY = "SANDBOX_BUSY"
    SANDBOX_ERROR = "SANDBOX_ERROR"
    RUNNER_ERROR = "RUNNER_ERROR"
    ISOLATION_UNAVAILABLE = "ISOLATION_UNAVAILABLE"
    PACKAGE_INVALID = "PACKAGE_INVALID"  # 包的 sha256 不符，或者没过运行器的解包检查
    WORKSPACE_TOO_LARGE = "WORKSPACE_TOO_LARGE"  # 技能脚本执行后的工作区超出上限
    RUNTIME_UNAVAILABLE = "RUNTIME_UNAVAILABLE"  # 没有清单要的运行环境
    EXECUTOR_ERROR = "EXECUTOR_ERROR"


# 用户代码还没开始跑，重来有意义（8.2）
RETRYABLE = frozenset({ExecutorCode.SANDBOX_BUSY, ExecutorCode.SANDBOX_ERROR})

_UNREACHABLE = "连不上工具执行服务"
_NOT_READY = "工具执行服务还没就绪"
_NOT_RECEIVED = "工具执行服务没有按时收完请求"
_TOO_LARGE = "代码和输入合计超过工具执行服务的请求上限"
_READ_TIMEOUT = "代码执行超时：工具执行服务没有按时返回"
_DISCONNECTED = "和工具执行服务的连接中断"
_BROKEN = "和工具执行服务的通信出错"

# 请求没有完整送到 executor：用户代码一定没跑
_NOT_SENT = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.WriteError,
    httpx.WriteTimeout,
)
# 请求发出去以后连接断了：executor 被强杀、重启
_DROPPED = (httpx.ReadError, httpx.RemoteProtocolError)


@dataclass(frozen=True, slots=True)
class ExecutorFailure:
    """没拿到 ExecuteResponse。message 给人看，不含地址、证书路径和请求内容。"""

    code: ExecutorCode
    message: str

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE


def failure_of_error(exc: httpx.HTTPError) -> ExecutorFailure:
    """httpx 的异常：建连阶段的可重试，请求发出去以后的不可重试。"""
    if isinstance(exc, httpx.ReadTimeout):
        return ExecutorFailure(ExecutorCode.TIMEOUT, _READ_TIMEOUT)
    if isinstance(exc, _NOT_SENT):
        return ExecutorFailure(ExecutorCode.SANDBOX_ERROR, _UNREACHABLE)
    message = _DISCONNECTED if isinstance(exc, _DROPPED) else _BROKEN
    return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, message)


def failure_of_status(status_code: int) -> ExecutorFailure:
    """200 以外的状态码（4.2：执行失败也是 200，原因在 error_code 里）。"""
    if status_code == httpx.codes.SERVICE_UNAVAILABLE:
        return ExecutorFailure(ExecutorCode.SANDBOX_ERROR, f"{_NOT_READY}（HTTP {status_code}）")
    if status_code == httpx.codes.REQUEST_TIMEOUT:
        return ExecutorFailure(ExecutorCode.SANDBOX_ERROR, f"{_NOT_RECEIVED}（HTTP {status_code}）")
    if status_code == httpx.codes.REQUEST_ENTITY_TOO_LARGE:
        return ExecutorFailure(ExecutorCode.RESOURCE_LIMIT, _TOO_LARGE)
    return ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, f"工具执行服务返回了 HTTP {status_code}")
