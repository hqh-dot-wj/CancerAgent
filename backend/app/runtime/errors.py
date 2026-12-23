"""运行接口的错误（docs/design/agent-v1.md 第 9.1 节）。一律 problem+json。

运行过程中的失败不在这里，记在 run.error_code（RunErrorCode，第 9.2 节）。
不存在和无权查看都报 404、不区分，免得被探测。
"""

from __future__ import annotations

from http import HTTPStatus

from app.core.errors import AppError
from app.iam.errors import bad_request, conflict, forbidden, not_found

RUN_INPUT_INVALID = "RUN_INPUT_INVALID"
HUMAN_INPUT_INVALID = "HUMAN_INPUT_INVALID"
HUMAN_INPUT_INVALID_TITLE = "填写的内容不符合表单"


def run_not_found() -> AppError:
    return not_found(code="RUN_NOT_FOUND", title="运行不存在")


def run_step_not_found() -> AppError:
    return not_found(code="RUN_STEP_NOT_FOUND", title="步骤不存在")


def run_file_not_found() -> AppError:
    return not_found(code="RUN_FILE_NOT_FOUND", title="文件不存在")


def run_file_expired() -> AppError:
    return AppError(
        status_code=HTTPStatus.GONE, code="RUN_FILE_EXPIRED", title="文件已过期，不能再下载"
    )


def run_not_paused() -> AppError:
    return conflict("RUN_NOT_PAUSED", "运行没有在等待处理")


def pending_item_not_found() -> AppError:
    return conflict("PENDING_ITEM_NOT_FOUND", "待处理项不存在或已经处理过")


def run_already_ended() -> AppError:
    return conflict("RUN_ALREADY_ENDED", "运行已经结束")


def run_input_invalid(detail: str, field: str | None = None) -> AppError:
    """field 是出错的开始节点字段名，带在扩展成员 field 里，前端把错误显示在这个字段下。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code=RUN_INPUT_INVALID,
        title="输入不符合开始节点的声明",
        detail=detail,
        extensions=None if field is None else {"field": field},
    )


def node_input_invalid(field: str, detail: str) -> AppError:
    """单节点试跑的 node_inputs 不对：field 是出错的键（「命名空间.名字」）。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code=RUN_INPUT_INVALID,
        title="试跑的输入不符合节点用到的变量",
        detail=detail,
        extensions={"field": field},
    )


def debug_node_invalid(detail: str) -> AppError:
    return bad_request("DEBUG_NODE_INVALID", "不能从这个节点调试", detail)


def human_input_invalid(detail: str, field: str | None = None) -> AppError:
    """人工输入不符合表单：field 是出错的字段名，带在扩展成员 field 里，前端把错误标在这个字段下；
    落不到字段上的（按钮不在表单上等）不带。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code=HUMAN_INPUT_INVALID,
        title=HUMAN_INPUT_INVALID_TITLE,
        detail=detail,
        extensions=None if field is None else {"field": field},
    )


def not_run_initiator() -> AppError:
    """能看到这次运行、但不是发起人：只有发起人能处理待处理项（第 5.3 节）。"""
    return forbidden(detail="只有发起这次运行的人能处理它的待处理项")


def base_run_incompatible(detail: str) -> AppError:
    return bad_request("BASE_RUN_INCOMPATIBLE", "不能沿用这次运行的变量", detail)


def debug_run_limit(limit: int) -> AppError:
    return AppError(
        status_code=HTTPStatus.TOO_MANY_REQUESTS,
        code="DEBUG_RUN_LIMIT",
        title="同时进行的调试运行太多",
        detail=f"每人最多同时进行 {limit} 个调试运行，等前面的结束后再试",
    )
