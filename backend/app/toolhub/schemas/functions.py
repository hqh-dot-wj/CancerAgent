"""函数工具的接口模型（docs/design/executor-v1.md 10.2–10.7）。路径相对 /api/admin/v1。

- 草稿 FunctionDraftOut、某个版本 FunctionVersionOut 带代码，要 tool.manage；版本列表
  FunctionVersionItem 不带代码，tool.read 就能看；
- 三份 schema 在模型里只要求是对象。可移植子集（10.3）、config_schema（10.4）的规则由服务层查，
  不合规时 400 FUNCTION_SCHEMA_INVALID，issues 里带 JSON Pointer；签名对不上时 400
  FUNCTION_SIGNATURE_MISMATCH，issues 列出差异；
- 代码按 UTF-8 字节数算，上限 256 KiB，由服务层查；模型只限字符数；
- 试运行、配置里的密钥只写不读（SecretStr），响应里只有提示。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field

from app.core.errors import ProblemDetail
from app.core.schemas import BaseSchema
from app.toolhub.function_tables import (
    FUNCTION_DESCRIPTION_MAX_LENGTH,
    FUNCTION_DOMAINS_MAX,
    FUNCTION_MEMORY_DEFAULT_MB,
    FUNCTION_NOTE_MAX_LENGTH,
    FUNCTION_OPERATION_PATTERN,
    FUNCTION_SOURCE_MAX_BYTES,
)
from app.toolhub.schemas.common import SecretValue, ToolhubInput, blank_to_none
from app.toolhub.schemas.function_config import ConfigName, ConfigValue, JsonSchema
from app.toolhub.schemas.tools import ToolDescription, ToolName
from app.toolhub.tables import HOST_MAX_LENGTH

FunctionOperation = Annotated[str, Field(pattern=FUNCTION_OPERATION_PATTERN)]
FunctionSource = Annotated[str, Field(min_length=1, max_length=FUNCTION_SOURCE_MAX_BYTES)]
FunctionDescription = Annotated[str, Field(max_length=FUNCTION_DESCRIPTION_MAX_LENGTH)]
FunctionNote = Annotated[
    str | None, Field(max_length=FUNCTION_NOTE_MAX_LENGTH), AfterValidator(blank_to_none)
]
# 同 FUNCTION_MEMORY_TIERS_MB；写成字面量，OpenAPI 里是枚举
MemoryMb = Literal[256, 512, 1024]
DomainName = Annotated[str, Field(min_length=1, max_length=HOST_MAX_LENGTH)]


class FunctionCreateIn(ToolhubInput):
    """POST /tools/functions：建出工具和草稿，草稿里是默认代码（10.2）。还没发布，不能调用。"""

    name: ToolName
    description: ToolDescription | None = None


class FunctionDraftIn(ToolhubInput):
    """PUT /tools/{id}/function：整份替换草稿，带 If-Match。不影响线上。

    第一次发布以后改操作名，400 FUNCTION_OPERATION_IMMUTABLE。allowed_domains 的规则见 6.3。
    """

    operation: FunctionOperation
    description: FunctionDescription = ""
    source: FunctionSource
    input_schema: JsonSchema
    output_schema: JsonSchema | None = None
    config_schema: JsonSchema
    allowed_domains: list[DomainName] = Field(default_factory=list, max_length=FUNCTION_DOMAINS_MAX)
    memory_mb: MemoryMb = FUNCTION_MEMORY_DEFAULT_MB
    side_effect: bool = True


class FunctionDraftOut(BaseSchema):
    """草稿，含代码。etag 和响应头的 ETag 相同，改草稿时放进 If-Match。"""

    tool_id: str
    operation: str
    description: str
    source: str
    input_schema: JsonSchema
    output_schema: JsonSchema | None
    config_schema: JsonSchema
    allowed_domains: list[str]
    memory_mb: int
    side_effect: bool
    operation_locked: bool = Field(description="发布过以后操作名不能再改")
    current_version_id: str | None
    current_version_number: int | None
    updated_by: str
    updated_at: datetime
    etag: str


class FunctionAnalyzeIn(ToolhubInput):
    """POST /tools/{id}/function/analyze：分析编辑器里的代码，不用先保存。"""

    source: FunctionSource


class FunctionAnalyzeOut(BaseSchema):
    """按签名和类型注解生成的草稿（10.3），只填进编辑器，由人确认后保存。"""

    description: str | None = Field(description="docstring 的摘要；没写时为空")
    input_schema: JsonSchema
    warnings: list[str] = Field(description="认不出的注解、仅位置参数等，给人看")


class SchemaIssueOut(BaseSchema):
    path: str = Field(description="JSON Pointer，如 /input_schema/properties/text/type")
    message: str


class StreamTextOut(BaseSchema):
    """脱敏、截断后的 stdout 或 stderr。"""

    text: str
    truncated: bool
    total_bytes: int


class FunctionTestIn(ToolhubInput):
    """POST /tools/{id}/function/test：在真实的沙箱里跑一次（10.6）。

    config、secrets 只在这一次覆盖工具级的值，不保存。target 是 current 而还没发布过时，
    409 FUNCTION_NOT_PUBLISHED。
    """

    arguments: dict[str, Any] = Field(default_factory=dict)
    target: Literal["draft", "current"] = "draft"
    config: dict[ConfigName, ConfigValue] | None = None
    secrets: dict[ConfigName, SecretValue] | None = None


class FunctionTestOut(BaseSchema):
    status: Literal["succeeded", "failed", "timeout"]
    output: dict[str, Any] | None
    output_issues: list[SchemaIssueOut] = Field(
        description="按 output_schema 校验出的问题；没有 output_schema 或校验通过时为空"
    )
    error_code: str | None = Field(description="executor 的错误码（5.7）")
    error_message: str | None
    traceback: str | None
    stdout: StreamTextOut
    stderr: StreamTextOut
    elapsed_ms: int


class FunctionPublishIn(ToolhubInput):
    """POST /tools/{id}/function/publish：校验草稿、在沙箱里 analyze 核对签名，再建版本。"""

    note: FunctionNote = None


class FunctionVersionItem(BaseSchema):
    """版本列表的一行，不含代码。"""

    id: str
    number: int
    operation: str
    note: str | None
    side_effect: bool
    memory_mb: int
    current: bool = Field(description="是不是当前版本")
    created_by: str
    created_at: datetime


class FunctionVersionOut(FunctionVersionItem):
    """某个版本，含代码。"""

    description: str
    source: str
    source_sha256: str
    input_schema: JsonSchema
    output_schema: JsonSchema | None
    config_schema: JsonSchema
    allowed_domains: list[str]


class FunctionConfigIn(ToolhubInput):
    """PUT /tools/{id}/function/config：工具级的配置和密钥（shared 的工具）。

    config 整份替换；secrets 里给了值的改掉，给 null 的清掉，没给的不动。按当前版本的
    config_schema 校验，还没发布时按草稿的。密钥短于 8 个字符，400 SECRET_TOO_SHORT。
    """

    config: dict[ConfigName, ConfigValue] = Field(default_factory=dict)
    secrets: dict[ConfigName, SecretValue | None] = Field(default_factory=dict)


class FunctionSchemaProblem(ProblemDetail):
    """函数工具的 400。带 issues 的：FUNCTION_SCHEMA_INVALID、FUNCTION_SIGNATURE_MISMATCH、
    FUNCTION_ANALYZE_FAILED、FUNCTION_ARGUMENTS_INVALID、FUNCTION_CONFIG_INVALID，路径相对请求体
    （发布时相对草稿）。

    SECRET_TOO_SHORT、FUNCTION_OPERATION_IMMUTABLE 等只有标准成员。
    """

    issues: list[SchemaIssueOut] | None = Field(
        default=None,
        description=(
            "FUNCTION_SCHEMA_INVALID、FUNCTION_SIGNATURE_MISMATCH、FUNCTION_ANALYZE_FAILED、"
            "FUNCTION_ARGUMENTS_INVALID、FUNCTION_CONFIG_INVALID 带，最多 20 项"
        ),
    )
