"""工具的接口模型（docs/design/toolhub-v1.md 第 3.2、3.3、9.2 节「工具」）。

- 认证 auth 按 kind 区分：{kind: none}、{kind: bearer, token}、
  {kind: headers, headers: [{name, value}]}；请求头名的语法和黑名单由服务层查
  （400 HEADER_NOT_ALLOWED），这里只限长度、个数、不重复；
- 服务地址只写不读：请求里是 SecretStr，响应里只有 server_origin 和 server_url_hint；
  凭据响应里只有 {kind, header_names, hint}；
- per_binding 而认证方式是 none、地址不合规，都由服务层报 400（CREDENTIAL_MODE_MISMATCH、
  TOOL_URL_NOT_ALLOWED），注册和修改走同一个错误码。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE, TEXT_RULE
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.schemas.common import (
    DefinitionHash,
    HeaderName,
    MaxConcurrency,
    OperationAnnotationsOut,
    OperationName,
    RateLimit,
    SecretValue,
    ServerInfoOut,
    ServerUrl,
    TimeoutMs,
    ToolhubInput,
    ToolhubWarning,
    blank_to_none,
    reject_nulls,
    unique_header_names,
)
from app.toolhub.schemas.function_config import FunctionToolOut
from app.toolhub.schemas.package_summary import PackageToolOut
from app.toolhub.tables import (
    AUTH_HEADERS_MAX,
    OPERATIONS_PER_TOOL_MAX,
    TIMEOUT_MS_DEFAULT,
    TOOL_DESCRIPTION_MAX_LENGTH,
    TOOL_NAME_MAX_LENGTH,
)

ToolName = Annotated[str, Field(min_length=1, max_length=TOOL_NAME_MAX_LENGTH), NAME_RULE]
ToolDescription = Annotated[
    str,
    Field(max_length=TOOL_DESCRIPTION_MAX_LENGTH),
    TEXT_RULE,
    AfterValidator(blank_to_none),
]


# ---------------------------------------------------------------- 认证


class NoAuthIn(ToolhubInput):
    kind: Literal["none"]


class BearerAuthIn(ToolhubInput):
    """发送 Authorization: Bearer <token>。"""

    kind: Literal["bearer"]
    token: SecretValue


class AuthHeaderIn(ToolhubInput):
    name: HeaderName
    value: SecretValue


class HeadersAuthIn(ToolhubInput):
    """1–5 个请求头，原样发送；名字存在工具上，值加密。"""

    kind: Literal["headers"]
    headers: list[AuthHeaderIn] = Field(min_length=1, max_length=AUTH_HEADERS_MAX)

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        unique_header_names(header.name for header in self.headers)
        return self


ToolAuthIn = Annotated[NoAuthIn | BearerAuthIn | HeadersAuthIn, Field(discriminator="kind")]


class ToolAuthOut(BaseSchema):
    """凭据只给脱敏提示，如 Bearer sk-ab…xyz、X-Api-Key: ab…yz；none 时 hint 为空。"""

    kind: AuthKind
    header_names: list[str]
    hint: str | None


# ---------------------------------------------------------------- 连接测试与注册


class ConnectionTestIn(ToolhubInput):
    """不落库，整体超时 15 秒（3.3）。"""

    server_url: ServerUrl
    auth: ToolAuthIn


class OperationPreviewOut(BaseSchema):
    """连接测试列出的一个操作；side_effect 是按 annotations 给的初始值（3.6）。"""

    name: str
    title: str | None
    description: str | None
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    annotations: OperationAnnotationsOut | None
    definition_hash: str
    side_effect: bool
    warnings: list[ToolhubWarning]


class ConnectionTestOut(BaseSchema):
    """warnings 是工具级的提示（超过 200 个操作、定义不合规被跳过）。"""

    protocol_version: str
    server_info: ServerInfoOut | None
    operations: list[OperationPreviewOut]
    warnings: list[ToolhubWarning]


class OperationChoiceIn(ToolhubInput):
    """管理员在连接测试结果上对一个操作的选择。哈希和注册时重新取到的一致才直接复核通过。"""

    name: OperationName
    definition_hash: DefinitionHash
    enabled: bool
    side_effect: bool


class ToolCreateIn(ToolhubInput):
    name: ToolName
    description: ToolDescription | None = None
    server_url: ServerUrl
    auth: ToolAuthIn
    credential_mode: CredentialMode = CredentialMode.SHARED
    timeout_ms: TimeoutMs = TIMEOUT_MS_DEFAULT
    operations: list[OperationChoiceIn] = Field(
        default_factory=list, max_length=OPERATIONS_PER_TOOL_MAX
    )

    @model_validator(mode="after")
    def _unique_operations(self) -> Self:
        names = [choice.name for choice in self.operations]
        if len(set(names)) != len(names):
            raise ValueError("operations 里的操作名不能重复")
        return self


# ---------------------------------------------------------------- 修改


# 显式传 null 表示清空的字段
TOOL_NULLABLE_UPDATE_FIELDS = frozenset({"description"})


class ToolUpdateIn(ToolhubInput):
    """不传的字段不改；description 传 null 清空，其余字段不能传 null。

    改 credential_mode：改成 shared 清掉各绑定自带的凭据；改成 per_binding 时，已有的绑定
    补上凭据之前都不能调用（9.2）。
    """

    name: ToolName | None = None
    description: ToolDescription | None = None
    credential_mode: CredentialMode | None = None
    timeout_ms: TimeoutMs | None = None
    max_concurrency: MaxConcurrency | None = None
    rate_limit_per_minute: RateLimit | None = None

    @model_validator(mode="after")
    def _reject_nulls(self) -> Self:
        reject_nulls(self, TOOL_NULLABLE_UPDATE_FIELDS)
        return self


class ToolConnectionIn(ToolhubInput):
    """换地址或凭据，都是只写；至少给一项。保存前先连一次，成功后立刻同步。"""

    server_url: ServerUrl | None = None
    auth: ToolAuthIn | None = None

    @model_validator(mode="after")
    def _require_one(self) -> Self:
        if self.server_url is None and self.auth is None:
            raise ValueError("server_url、auth 至少给一项")
        return self


# ---------------------------------------------------------------- 响应


class ToolUsableItem(BaseSchema):
    """GET /tools?action=use 的一项：画布和绑定弹窗用，不含服务地址和凭据提示。

    credential_mode、auth_kind、auth_header_names 是绑定弹窗按认证方式收集自带凭据要用的
    （per_binding 时，admin-agent-v1.md 4.4）。
    """

    id: str
    name: str
    type: ToolType
    status: ToolStatus
    credential_mode: CredentialMode
    auth_kind: AuthKind
    auth_header_names: list[str]
    operation_count: int = Field(description="可调用的操作数")
    my_actions: list[str]


class ToolListItem(ToolUsableItem):
    """GET /tools（不带 action=use）的一项，要 tool.read。"""

    source: ToolSource
    update_available: bool = Field(description="仓库里有更高的正式版；只有从仓库装的才会为真")
    server_origin: str | None
    pending_review_count: int = Field(description="启用着的、待复核或已变更的操作数")
    sync_status: SyncStatus
    last_synced_at: datetime | None


class ToolOut(BaseSchema):
    """工具详情。地址只有源和脱敏后的样子，凭据只有提示；etag 和响应头的 ETag 相同。"""

    id: str
    name: str
    description: str | None
    type: ToolType
    source: ToolSource
    status: ToolStatus
    server_origin: str | None
    server_url_hint: str | None
    auth: ToolAuthOut
    credential_mode: CredentialMode
    protocol_version: str | None
    server_info: ServerInfoOut | None
    timeout_ms: int
    max_concurrency: int
    rate_limit_per_minute: int
    operation_count: int = Field(description="可调用的操作数")
    pending_review_count: int = Field(description="启用着的、待复核或已变更的操作数")
    sync_status: SyncStatus
    sync_warnings: list[ToolhubWarning]
    last_synced_at: datetime | None
    next_sync_at: datetime | None
    last_sync_error: str | None
    last_call_error: str | None
    last_call_error_at: datetime | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    my_actions: list[str]
    etag: str
    function: FunctionToolOut | None = Field(
        default=None,
        description="后台编写的函数工具才有：当前版本和工具级的配置（executor-v1.md 10.4）",
    )
    package: PackageToolOut | None = Field(
        default=None, description="从仓库装的工具才有：包、当前版本和工具级的配置"
    )


class ToolDisabledOut(ToolOut):
    """停用的响应：另带会受影响的智能体数（当前版本用到它的任一绑定）。"""

    affected_agent_count: int


class ToolSyncOut(BaseSchema):
    """手动同步的结果：新增、定义变了、从服务上消失的操作名。"""

    added: list[str]
    changed: list[str]
    removed: list[str]


class ToolReferenceOut(BaseSchema):
    """工具详情「引用」页签的一行：用到这个工具的一个绑定。"""

    agent_id: str
    agent_name: str | None = Field(description="智能体名称；引用源给不出时为空")
    binding_id: str
    alias: str
    in_use: bool = Field(description="当前线上版本是否引用这个绑定")
    version: int | None = Field(description="引用它的线上版本号；没被引用时为空")
