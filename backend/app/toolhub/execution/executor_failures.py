"""executor 报的失败怎么交回去（docs/design/executor-v1.md 10.5 的表），函数工具和技能脚本共用。

有副作用的代码再跑一遍可能做两次，所以说明里要写清楚跑没跑过：

- 没有运行：排队超时、沙箱没起来、连不上 executor，没有要的隔离级别或运行环境，包没过检查。说
  「执行服务暂时不可用，……没有运行」；
- 可能已经运行过：运行器没有返回有效的结果、和 executor 的连接断了、响应不合协议。说「执行服务没有
  返回结果，……可能已经运行过」。超时也一样，另是 timeout、TOOL_TIMEOUT；
- 其余（资源类、输出类、不认识的）用 executor 给的说明（已脱敏），没给的用各自的说法。
前两类调用方改什么参数都没用，说明里不写原因：写进 last_call_error 的另带错误码，管理员才知道是
哪一种；executor 给的原因记进日志。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass

from app.toolhub.enums import CallErrorCode
from app.toolhub.execution.call_effects import failure_result
from app.toolhub.executor.errors import ExecutorCode
from app.toolhub.service import ToolCallResult

__all__ = ["FailureWording", "failed_run_result", "failure_note"]

logger = logging.getLogger(__name__)

_NOT_RUN = frozenset(
    code.value
    for code in (
        ExecutorCode.SANDBOX_BUSY,
        ExecutorCode.SANDBOX_ERROR,
        ExecutorCode.ISOLATION_UNAVAILABLE,
        ExecutorCode.PACKAGE_INVALID,
        ExecutorCode.RUNTIME_UNAVAILABLE,
    )
)
_NO_RESULT = frozenset({ExecutorCode.RUNNER_ERROR.value, ExecutorCode.EXECUTOR_ERROR.value})


@dataclass(frozen=True, slots=True)
class FailureWording:
    """subject 是跑的什么（函数、脚本）。executor 没给说明时：by_code 按错误码，其余用 fallback。"""

    subject: str
    fallback: str
    by_code: Mapping[str, str]


def failed_run_result(
    code: str, detail: str | None, wording: FailureWording, elapsed_ms: int
) -> ToolCallResult:
    """detail 是 executor 给的说明，已脱敏。"""
    if code in _NOT_RUN | _NO_RESULT:
        extra = {"error_code": code, "cause": detail}
        logger.warning("toolhub.call.executor_failed", extra=extra)
    may_have_run = f"{wording.subject}可能已经运行过"
    if code == ExecutorCode.TIMEOUT:
        message = f"调用超时，{may_have_run}"
        return failure_result(CallErrorCode.TOOL_TIMEOUT, message, elapsed_ms, timeout=True)
    if code in _NOT_RUN:
        message = f"执行服务暂时不可用，{wording.subject}没有运行"
    elif code in _NO_RESULT:
        message = f"执行服务没有返回结果，{may_have_run}"
    else:
        message = detail or wording.by_code.get(code, wording.fallback)
    return failure_result(CallErrorCode.TOOL_FAILED, message, elapsed_ms, timeout=False)


def failure_note(code: str | None, message: str) -> str:
    """写进 last_call_error 的说明。"""
    return f"{message}（{code}）" if code in _NOT_RUN | _NO_RESULT else message
