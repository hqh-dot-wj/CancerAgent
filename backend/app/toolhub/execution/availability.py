"""一个操作能不能被某个绑定调用、调用前要不要用户确认（docs/design/toolhub-v1.md 2.7、8.3、4.5、
第 11 节）。

判断复用绑定接口的 binding_issue、operation_issue（admin/binding_rules.py）：画布上显示的可用状态，
和运行时交给模型、真正调用时的判断是同一组函数。这里只补上「操作不在绑定里」这一条。
check_bindings 按 8.3 的顺序把发布人的使用权插在工具状态（TOOL_STATUS_ISSUES）和凭据之间。
发布校验报问题码；线上运行映射成调用错误码：删除、移除、吊销报 REPUBLISH_REQUIRED（要重新发布），
停用、待复核、缺凭据、缺必填配置报 TOOL_UNAVAILABLE（处理后马上恢复）。
needs_confirmation 也是同一个：页面上显示的、告诉 runtime 要确认的、没确认就不执行的，一定是同一批。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.toolhub.admin import binding_rules
from app.toolhub.enums import CallErrorCode, ToolhubIssueCode
from app.toolhub.execution.rows import BoundOperation, BoundTool
from app.toolhub.tables import ToolBindingTable, ToolOperationTable

__all__ = [
    "CALL_ERRORS",
    "CALL_MESSAGES",
    "TOOL_STATUS_ISSUES",
    "binding_issue",
    "is_callable",
    "needs_confirmation",
    "operation_issue",
]

Issue = ToolhubIssueCode

# binding_issue 里属于工具状态的两个：8.3 里排在发布人的使用权之前，缺凭据排在它之后
TOOL_STATUS_ISSUES = frozenset({Issue.TOOL_REVOKED, Issue.TOOL_DISABLED})

# 问题码 → 线上运行的调用错误码（第 11 节的「线上运行」一列）
CALL_ERRORS: Mapping[Issue, CallErrorCode] = MappingProxyType(
    {
        Issue.TOOL_BINDING_NOT_FOUND: CallErrorCode.REPUBLISH_REQUIRED,
        Issue.TOOL_REVOKED: CallErrorCode.REPUBLISH_REQUIRED,
        Issue.TOOL_DISABLED: CallErrorCode.TOOL_UNAVAILABLE,
        Issue.TOOL_NOT_USABLE: CallErrorCode.REPUBLISH_REQUIRED,
        Issue.CREDENTIAL_NOT_FOUND: CallErrorCode.TOOL_UNAVAILABLE,
        Issue.TOOL_OPERATION_NOT_FOUND: CallErrorCode.REPUBLISH_REQUIRED,
        Issue.TOOL_OPERATION_REMOVED: CallErrorCode.REPUBLISH_REQUIRED,
        Issue.TOOL_OPERATION_PENDING_REVIEW: CallErrorCode.TOOL_UNAVAILABLE,
        Issue.FUNCTION_CONFIG_MISSING: CallErrorCode.TOOL_UNAVAILABLE,
        Issue.PACKAGE_CONFIG_MISSING: CallErrorCode.TOOL_UNAVAILABLE,
    }
)
# 调用失败时给 runtime 和模型看的说明
CALL_MESSAGES: Mapping[Issue, str] = MappingProxyType(
    {
        Issue.TOOL_BINDING_NOT_FOUND: "工具绑定不存在，需要重新发布",
        Issue.TOOL_REVOKED: "工具已被吊销，需要换用别的工具后重新发布",
        Issue.TOOL_DISABLED: "工具或操作已被管理员停用",
        Issue.TOOL_NOT_USABLE: "发布人对工具没有使用权",
        Issue.CREDENTIAL_NOT_FOUND: "这个绑定还没有配置凭据",
        Issue.TOOL_OPERATION_NOT_FOUND: "操作不在这个绑定里，需要重新发布",
        Issue.TOOL_OPERATION_REMOVED: "操作已从服务上移除，需要重新发布",
        Issue.TOOL_OPERATION_PENDING_REVIEW: "操作的定义有变化，等管理员复核后才能调用",
        Issue.FUNCTION_CONFIG_MISSING: "函数工具必填的配置还没有填",
        Issue.PACKAGE_CONFIG_MISSING: "工具必填的配置还没有填",
    }
)


def binding_issue(bound: BoundTool) -> Issue | None:
    """工具和绑定这一层：吊销、停用、per_binding 的绑定缺自带凭据（2.7 第 1、4 条）。"""
    return binding_rules.binding_issue(bound.tool, bound.binding)


def operation_issue(bound_op: BoundOperation | None) -> Issue | None:
    """操作这一层：不在绑定里（2.7 第 3 条）；已移除、待复核、被停用同绑定接口的判断。"""
    if bound_op is None:
        return Issue.TOOL_OPERATION_NOT_FOUND
    return binding_rules.operation_issue(bound_op.definition)


def is_callable(bound: BoundTool, bound_op: BoundOperation | None) -> bool:
    """2.7 的四条（不含发布人的使用权）。"""
    return binding_issue(bound) is None and operation_issue(bound_op) is None


def needs_confirmation(binding: ToolBindingTable, definition: ToolOperationTable) -> bool:
    return binding_rules.needs_confirmation(binding, definition)
