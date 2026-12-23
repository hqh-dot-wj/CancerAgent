"""绑定的接口模型（docs/design/toolhub-v1.md 第 7、9.2 节「绑定」，agent-v1.md 第 8 节）。

- 新建要对智能体有 edit、对工具有 use（服务层用 authorize_resource 查，请求体里的 tool_id
  绕不过去）；alias、tool_id 创建后不能改，PATCH 里带了直接 422；
- config_override 只在工具是 per_binding 时带凭据，按工具的 auth_kind 二选一：
  {"credential": {"token": "…"}} 或 {"credential": {"headers": {"X-Api-Key": "…"}}}。
  凭据加密后存进 secret_enc，config_override 列仍是 {}；响应里只有 credential: {configured, hint}；
- 凭据和 credential_mode、auth_kind 对不上由服务层报 400（CREDENTIAL_MODE_MISMATCH、
  CREDENTIAL_KIND_MISMATCH），请求头名的语法和黑名单报 HEADER_NOT_ALLOWED；
- per_binding 的函数工具、技能（executor-v1.md 10.4，store-v1.md 7.6）不带 credential，改带
  config、secrets：config 存进 config_override 列，secrets 加密后存进 secret_enc，提示进
  secret_hints。按工具当前版本的 config_schema 校验；密钥短于 8 个字符报 400 SECRET_TOO_SHORT。
  响应里是 function_config；
- 技能整体绑定，不选操作；别的工具至少选一个。由服务层查：TOOL_TYPE_MISMATCH、
  TOOL_OPERATIONS_REQUIRED。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import AfterValidator, Field, model_validator

from app.core.schemas import BaseSchema
from app.toolhub.enums import AuthKind, CredentialMode, ToolhubIssueCode, ToolStatus, ToolType
from app.toolhub.schemas.common import (
    Alias,
    HeaderName,
    OperationName,
    RateLimit,
    ResourceId,
    SecretValue,
    ToolhubInput,
    reject_nulls,
    unique_header_names,
    unique_items,
)
from app.toolhub.schemas.function_config import (
    CONFIG_ITEMS_MAX,
    ConfigName,
    ConfigValue,
    FunctionConfigOut,
)
from app.toolhub.tables import AUTH_HEADERS_MAX, BINDING_OPERATIONS_MAX

EnabledOperations = Annotated[
    list[OperationName],
    Field(max_length=BINDING_OPERATIONS_MAX),
    AfterValidator(unique_items),
]


class BearerCredentialIn(ToolhubInput):
    """工具的 auth_kind 是 bearer 时：绑定自己的令牌。"""

    token: SecretValue


class HeadersCredentialIn(ToolhubInput):
    """工具的 auth_kind 是 headers 时：请求头名要和工具的 auth_header_names 一一对应。"""

    headers: dict[HeaderName, SecretValue] = Field(min_length=1, max_length=AUTH_HEADERS_MAX)

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        unique_header_names(self.headers)
        return self


class BindingConfigOverrideIn(ToolhubInput):
    """MCP 工具只有 credential 一项；不带凭据时传 {} 或不传。

    per_binding 的函数工具、技能用 config、secrets：config 整份替换（不传不改）；secrets 里给了
    值的改掉，给 null 的清掉，没给的不动。
    """

    credential: BearerCredentialIn | HeadersCredentialIn | None = None
    config: dict[ConfigName, ConfigValue] | None = Field(default=None, max_length=CONFIG_ITEMS_MAX)
    secrets: dict[ConfigName, SecretValue | None] | None = Field(
        default=None, max_length=CONFIG_ITEMS_MAX
    )


class ToolBindingCreateIn(ToolhubInput):
    """alias 不填时按工具名生成（7.2）；enabled_operations 每项都要可调用（2.7 的前两条）。"""

    tool_id: ResourceId
    alias: Alias | None = None
    enabled_operations: EnabledOperations = Field(
        default_factory=list, description="至少一个；技能整体绑定，不传"
    )
    require_confirmation: bool = False
    config_override: BindingConfigOverrideIn = Field(default_factory=BindingConfigOverrideIn)
    rate_limit_per_minute: RateLimit | None = None


# 显式传 null 表示清空的字段：限流清空后只受工具级限流
BINDING_NULLABLE_UPDATE_FIELDS = frozenset({"rate_limit_per_minute"})


class ToolBindingUpdateIn(ToolhubInput):
    """不传的字段不改。去掉线上版本的工具节点还在用的操作时 409 TOOL_BINDING_IN_USE（7.1）。

    config_override.credential 是更换凭据，不能读取；require_confirmation 改了马上影响后续调用。
    """

    enabled_operations: EnabledOperations | None = None
    require_confirmation: bool | None = None
    config_override: BindingConfigOverrideIn | None = None
    rate_limit_per_minute: RateLimit | None = None

    @model_validator(mode="after")
    def _reject_nulls(self) -> Self:
        reject_nulls(self, BINDING_NULLABLE_UPDATE_FIELDS)
        return self


class BindingToolOut(BaseSchema):
    """绑定的工具。认证方式和请求头名给编辑弹窗按工具的写法更换凭据用。"""

    id: str
    name: str
    type: ToolType
    status: ToolStatus
    credential_mode: CredentialMode
    auth_kind: AuthKind
    auth_header_names: list[str]


class BindingCredentialOut(BaseSchema):
    configured: bool
    hint: str | None


class BindingOperationOut(BaseSchema):
    """绑定启用的一个操作。字段取自复核过的定义；available 为假时 unavailable_code 说明原因。"""

    operation: str
    function_name: str
    title: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    side_effect: bool
    requires_confirmation: bool = Field(description="side_effect 或绑定的 require_confirmation")
    available: bool = Field(description="现在能不能调用，画布据此把不可用的标出来")
    unavailable_code: ToolhubIssueCode | None = Field(
        default=None,
        description=(
            "不可用的原因：TOOL_DISABLED（工具或操作停用）、TOOL_REVOKED、"
            "TOOL_OPERATION_PENDING_REVIEW、TOOL_OPERATION_REMOVED、CREDENTIAL_NOT_FOUND、"
            "FUNCTION_CONFIG_MISSING、PACKAGE_CONFIG_MISSING（必填的配置还没有值）"
        ),
    )
    timeout_ms: int


class ToolBindingOut(BaseSchema):
    """etag 是 PATCH 要带的 If-Match（列表里每一项各有自己的）。"""

    id: str
    alias: str
    tool: BindingToolOut
    operations: list[BindingOperationOut] = Field(
        description="启用的操作；技能是当前版本的全部脚本，function_name 都是 run_skill_script"
    )
    require_confirmation: bool
    credential: BindingCredentialOut
    function_config: FunctionConfigOut | None = Field(
        default=None, description="只有 per_binding 的函数工具、技能有：绑定上的配置和密钥提示"
    )
    rate_limit_per_minute: int | None
    created_at: datetime
    updated_at: datetime
    etag: str
