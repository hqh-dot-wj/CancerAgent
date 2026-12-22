"""智能体接口的错误（docs/design/agent-v1.md 第 9.1 节）。一律 problem+json。

不存在和无权查看都报 404、不区分，免得被探测。业务校验不通过报 400，和 iam、model_hub 一致。
"""

from __future__ import annotations

from collections.abc import Sequence
from http import HTTPStatus
from typing import TYPE_CHECKING

from app.core.errors import AppError
from app.iam.errors import bad_request, conflict, not_found

if TYPE_CHECKING:
    # 只用作注解：校验包以后可能反过来用这里的错误，运行时不导入，免得循环导入
    from app.agent.validation.report import Issue


def agent_not_found() -> AppError:
    return not_found(code="AGENT_NOT_FOUND", title="智能体不存在")


def agent_version_not_found() -> AppError:
    return not_found(code="AGENT_VERSION_NOT_FOUND", title="版本不存在")


def agent_node_not_found() -> AppError:
    return not_found(code="AGENT_NODE_NOT_FOUND", title="节点不存在")


def agent_not_published() -> AppError:
    return conflict("AGENT_NOT_PUBLISHED", "智能体还没有发布过")


def graph_invalid(issues: Sequence[Issue]) -> AppError:
    """发布、调试、回滚时图有 error 级问题；保存草稿时节点 id 重复、超过数量上限。

    扩展成员 issues 和保存草稿响应里的 issues 同一结构，前端按 code 逐条显示。
    """
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="GRAPH_INVALID",
        title="图里有问题，需要先修改",
        detail=f"共 {len(issues)} 个问题",
        extensions={"issues": [issue.model_dump(mode="json") for issue in issues]},
    )


def dsl_version_unsupported(version: object) -> AppError:
    """版本号来自请求或库里的原始 JSON，不一定是整数，原样写进说明。"""
    return bad_request(
        "DSL_VERSION_UNSUPPORTED", "不支持这个版本的图", f"不认识的 dsl_version：{version}"
    )


def agent_kind_mismatch() -> AppError:
    return bad_request("AGENT_KIND_MISMATCH", "图的类型和智能体的类型不一致")


def draft_revision_mismatch() -> AppError:
    """调试运行带的 draft_revision 不是最新的：和 If-Match 不一致同一个错误码（core 的 412）。"""
    return AppError(
        status_code=HTTPStatus.PRECONDITION_FAILED,
        code="ETAG_MISMATCH",
        title="草稿已被其他人修改",
        detail="draft_revision 不是最新的，请刷新后重试",
    )


def invalid_cursor() -> AppError:
    """游标能解码、但排序键不合法：和 core 的 decode_cursor 报同样的错。"""
    return bad_request("INVALID_CURSOR", "分页游标无效", "无法解析请求传入的分页 cursor 参数")
