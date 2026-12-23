"""绑定的规则与响应（docs/design/toolhub-v1.md 第 2.7、6、7.1、9.2 节「绑定」，store-v1.md 7.6）。

纯函数，不读库：
- 能不能调用（2.7）：binding_issue 看工具和绑定（停用、吊销、缺自带凭据），operation_issue 看
  操作（已移除、待复核、被停用）；先看前者。available 为假时 unavailable_code 是第一个原因；
- 要不要用户确认：needs_confirmation，页面上显示的、交给 runtime 的、调用时把关的是同一个判断；
- 绑定自带的凭据（7.1、9.2）：只有 per_binding 的工具能带，写法按工具的 auth_kind 二选一，
  headers 的请求头名要和工具的 auth_header_names 一一对应（不区分大小写，存成工具上的写法）；
- 响应：操作按工具里的顺序排，字段取自复核过的定义（没复核过的取当前定义），凭据只给提示。
  per_binding 的函数工具和技能另带 function_config（绑定上的配置和密钥提示，config_schema 取工具
  当前版本的），它们的绑定没有 credential，configured 恒为假。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.crypto import EnvelopeCipher
from app.toolhub.admin.function_views import config_out
from app.toolhub.admin.operation_views import (
    display_title,
    input_schema_of,
    output_schema_of,
)
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    ReviewStatus,
    ToolhubIssueCode,
    ToolStatus,
    ToolType,
)
from app.toolhub.errors import (
    credential_kind_mismatch,
    credential_mode_mismatch,
    header_not_allowed,
)
from app.toolhub.execution.secrets import (
    SecretColumn,
    encrypt_secret,
    header_values_secret,
    mcp_secret_hint,
)
from app.toolhub.function_rules import function_issue
from app.toolhub.schemas.bindings import (
    BearerCredentialIn,
    BindingCredentialOut,
    BindingOperationOut,
    BindingToolOut,
    HeadersCredentialIn,
    ToolBindingOut,
)
from app.toolhub.schemas.common import is_mcp_auth_header_allowed, row_etag
from app.toolhub.schemas.function_config import FunctionConfigOut
from app.toolhub.tables import (
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)

__all__ = [
    "BINDING_TABLE",
    "BindingSecret",
    "BindingView",
    "binding_etag",
    "binding_issue",
    "binding_out",
    "binding_secret",
    "is_callable",
    "needs_confirmation",
    "not_callable",
    "operation_issue",
    "ordered_operations",
]

BINDING_TABLE = "tool_binding"

type BindingCredentialIn = BearerCredentialIn | HeadersCredentialIn
_Issue = ToolhubIssueCode


@dataclass(frozen=True, slots=True)
class BindingSecret:
    """要加密的明文和脱敏提示。明文只在这次请求里经手，不进审计和日志。"""

    plaintext: str
    hint: str | None

    def encrypt(self, cipher: EnvelopeCipher, binding_id: str) -> str:
        return encrypt_secret(cipher, SecretColumn.BINDING_CREDENTIAL, binding_id, self.plaintext)


@dataclass(frozen=True, slots=True)
class BindingView:
    """组一个绑定的响应要用的行：工具、工具的全部操作（按名字）、绑定启用的操作。

    config_schema 只有 per_binding 的函数工具和技能有：工具当前版本的，校验和响应都按它。
    """

    binding: ToolBindingTable
    tool: InstalledToolTable
    operations: Mapping[str, ToolOperationTable]
    links: Sequence[ToolBindingOperationTable]
    config_schema: Mapping[str, Any] | None = None


def binding_etag(row: ToolBindingTable) -> str:
    return row_etag(BINDING_TABLE, row.id, row.version)


# ---------------------------------------------------------------- 能不能调用


def is_callable(row: ToolOperationTable | None) -> bool:
    """2.7 的第 2 条：复核通过而且启用着。工具是否启用另外看。"""
    return row is not None and row.review_status == ReviewStatus.APPROVED and row.enabled


def not_callable(
    requested: Iterable[str], operations: Mapping[str, ToolOperationTable]
) -> list[str]:
    """选了的操作里不能调用的：待复核、已移除、被停用，或工具里没有。"""
    return [name for name in requested if not is_callable(operations.get(name))]


def ordered_operations(
    requested: Iterable[str], operations: Mapping[str, ToolOperationTable]
) -> list[str]:
    """按工具里的顺序（position）排；工具里没有的排在最后，按名字排。"""
    wanted = set(requested)
    known = sorted(
        (row for row in operations.values() if row.name in wanted), key=lambda r: r.position
    )
    unknown = sorted(wanted.difference(operations))
    return [row.name for row in known] + unknown


def binding_issue(tool: InstalledToolTable, binding: ToolBindingTable) -> _Issue | None:
    """2.7 的第 1、4 条：工具启用；per_binding 的 MCP 工具，绑定要有自带凭据。函数工具和技能换成
    另外两条：后台编写的要发布过，必填的配置都有值（function_rules.function_issue）。"""
    if tool.status == ToolStatus.REVOKED:
        return _Issue.TOOL_REVOKED
    if tool.status != ToolStatus.ENABLED:
        return _Issue.TOOL_DISABLED
    if tool.type != ToolType.MCP:
        return function_issue(tool, binding)
    if tool.credential_mode == CredentialMode.PER_BINDING and binding.secret_enc is None:
        return _Issue.CREDENTIAL_NOT_FOUND
    return None


def operation_issue(row: ToolOperationTable | None) -> _Issue | None:
    """2.7 的第 2 条；停用的操作同停用的工具，报 TOOL_DISABLED（第 11 节）。"""
    if row is None or row.review_status == ReviewStatus.REMOVED:
        return _Issue.TOOL_OPERATION_REMOVED
    if row.review_status != ReviewStatus.APPROVED:
        return _Issue.TOOL_OPERATION_PENDING_REVIEW
    if not row.enabled:
        return _Issue.TOOL_DISABLED
    return None


# ---------------------------------------------------------------- 绑定自带的凭据


def _has_side_effect(row: ToolOperationTable | None) -> bool:
    """工具里已经没有这个操作的，按有副作用处理：宁可多一次确认。"""
    return row is None or row.side_effect


def needs_confirmation(binding: ToolBindingTable, row: ToolOperationTable | None) -> bool:
    """调用前要不要用户确认：操作有副作用，或者绑定设了需确认。"""
    return _has_side_effect(row) or binding.require_confirmation


def _headers_secret(tool: InstalledToolTable, credential: HeadersCredentialIn) -> BindingSecret:
    for name in credential.headers:
        if not is_mcp_auth_header_allowed(name):
            raise header_not_allowed(name)
    expected = {name.lower(): name for name in tool.auth_header_names}
    given = {name.lower(): secret for name, secret in credential.headers.items()}
    if set(given) != set(expected):
        names = "、".join(tool.auth_header_names)
        raise credential_kind_mismatch(f"请求头要和工具的一一对应：{names}")
    values = {expected[key]: secret.get_secret_value() for key, secret in given.items()}
    plaintext = header_values_secret(values)
    hint = mcp_secret_hint(AuthKind.HEADERS.value, list(tool.auth_header_names), plaintext)
    return BindingSecret(plaintext=plaintext, hint=hint)


def binding_secret(tool: InstalledToolTable, credential: BindingCredentialIn) -> BindingSecret:
    """校验一份绑定凭据并转成要加密的明文。"""
    if tool.credential_mode != CredentialMode.PER_BINDING:
        raise credential_mode_mismatch("工具共用工具级凭据，绑定不能自带凭据")
    if isinstance(credential, BearerCredentialIn):
        if tool.auth_kind != AuthKind.BEARER:
            raise credential_kind_mismatch("工具的认证方式不是 Bearer 令牌")
        token = credential.token.get_secret_value()
        return BindingSecret(
            plaintext=token, hint=mcp_secret_hint(AuthKind.BEARER.value, [], token)
        )
    if tool.auth_kind != AuthKind.HEADERS:
        raise credential_kind_mismatch("工具的认证方式不是自定义请求头")
    return _headers_secret(tool, credential)


# ---------------------------------------------------------------- 响应


def _definition(row: ToolOperationTable | None) -> dict[str, object]:
    if row is None:
        return {}
    return row.approved_definition or row.current_definition


def _operation_out(
    view: BindingView, link: ToolBindingOperationTable, base_issue: _Issue | None
) -> BindingOperationOut:
    row = view.operations.get(link.operation)
    definition = _definition(row)
    issue = base_issue or operation_issue(row)
    return BindingOperationOut(
        operation=link.operation,
        function_name=link.function_name,
        title=display_title(definition, link.operation),
        input_schema=input_schema_of(definition),
        output_schema=output_schema_of(definition),
        side_effect=_has_side_effect(row),
        requires_confirmation=needs_confirmation(view.binding, row),
        available=issue is None,
        unavailable_code=issue,
        timeout_ms=view.tool.timeout_ms,
    )


def _tool_out(tool: InstalledToolTable) -> BindingToolOut:
    return BindingToolOut(
        id=tool.id,
        name=tool.name,
        type=ToolType(tool.type),
        status=ToolStatus(tool.status),
        credential_mode=CredentialMode(tool.credential_mode),
        auth_kind=AuthKind(tool.auth_kind),
        auth_header_names=list(tool.auth_header_names),
    )


def _function_config(view: BindingView) -> FunctionConfigOut | None:
    tool, binding = view.tool, view.binding
    if tool.type == ToolType.MCP or tool.credential_mode != CredentialMode.PER_BINDING:
        return None
    return config_out(view.config_schema, binding.config_override, binding.secret_hints)


def binding_out(view: BindingView) -> ToolBindingOut:
    binding = view.binding
    links = {link.operation: link for link in view.links}
    order = ordered_operations(links, view.operations)
    base_issue = binding_issue(view.tool, binding)
    mcp = view.tool.type == ToolType.MCP
    return ToolBindingOut(
        id=binding.id,
        alias=binding.alias,
        tool=_tool_out(view.tool),
        operations=[_operation_out(view, links[name], base_issue) for name in order],
        require_confirmation=binding.require_confirmation,
        credential=BindingCredentialOut(
            configured=mcp and binding.secret_enc is not None, hint=binding.secret_hint
        ),
        function_config=_function_config(view),
        rate_limit_per_minute=binding.rate_limit_per_minute,
        created_at=binding.created_at,
        updated_at=binding.updated_at,
        etag=binding_etag(binding),
    )
