"""运行接口的错误（docs/design/agent-v1.md 第 9.1 节）。一律 problem+json。

运行过程中的失败不在这里，记在 run.error_code（RunErrorCode，第 9.2 节）。
不存在和无权查看都报 404、不区分，免得被探测。
"""

from __future__ import annotations

from http import HTTPStatus

from app.core.errors import AppError
from app.iam.errors import bad_request, conflict, not_found


def run_not_found() -> AppError:
    return not_found(code="RUN_NOT_FOUND", title="运行不存在")


def run_step_not_found() -> AppError:
    return not_found(code="RUN_STEP_NOT_FOUND", title="步骤不存在")


def run_not_paused() -> AppError:
    return conflict("RUN_NOT_PAUSED", "运行没有在等待处理")


def pending_item_not_found() -> AppError:
    return conflict("PENDING_ITEM_NOT_FOUND", "待处理项不存在或已经处理过")


def run_already_ended() -> AppError:
    return conflict("RUN_ALREADY_ENDED", "运行已经结束")


def run_input_invalid(detail: str) -> AppError:
    return bad_request("RUN_INPUT_INVALID", "输入不符合开始节点的声明", detail)


def human_input_invalid(detail: str) -> AppError:
    return bad_request("HUMAN_INPUT_INVALID", "填写的内容不符合表单", detail)


def base_run_incompatible(detail: str) -> AppError:
    return bad_request("BASE_RUN_INCOMPATIBLE", "不能沿用这次运行的变量", detail)


def debug_run_limit(limit: int) -> AppError:
    return AppError(
        status_code=HTTPStatus.TOO_MANY_REQUESTS,
        code="DEBUG_RUN_LIMIT",
        title="同时进行的调试运行太多",
        detail=f"每人最多同时进行 {limit} 个调试运行，等前面的结束后再试",
    )
