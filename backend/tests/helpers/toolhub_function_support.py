"""函数工具测试共用的数据和替身（docs/design/executor-v1.md 10）。

- function_tool、function_draft、function_version、function_operation：字段都填全的 ORM 行，内存
  仓储直接用，集成测试也能 session.add；
- FakeFunctionExecutor：FunctionExecutor 的替身，记下每次 run、analyze 的参数，返回预先放好的结果；
- 密钥一律用一眼能看出是测试值的假值。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from app.core.crypto import EnvelopeCipher
from app.core.utils import new_prefixed_id, utcnow
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    ReviewStatus,
    SideEffectSource,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)
from app.toolhub.execution.function_runs import (
    FunctionAnalysis,
    FunctionAnalyzeResult,
    FunctionCode,
    FunctionInvocation,
    FunctionParameter,
    FunctionRunResult,
    OutputIssue,
)
from app.toolhub.execution.secrets import (
    SecretColumn,
    encrypt_secret,
    function_secret_hints,
    function_secrets_plaintext,
)
from app.toolhub.function_tables import (
    FUNCTION_VERSION_ID_PREFIX,
    ToolFunctionDraftTable,
    ToolFunctionVersionTable,
)
from app.toolhub.mcp.discovery import definition_hash
from app.toolhub.service import StreamText
from app.toolhub.tables import TOOL_ID_PREFIX, InstalledToolTable, ToolOperationTable
from tests.helpers.toolhub_admin_seed import ADMIN_ID

SECRET_VALUE = "test-secret-value-01"
OTHER_SECRET_VALUE = "test-secret-value-02"
# 平台的密钥环里没有这一版主密钥：用它加密的，平台解不开
LOST_CIPHER = EnvelopeCipher(active_version=9, key_ring={9: "test-only-lost-master-key-0123"})
SOURCE = '''def main(*, text: str, ctx) -> dict:
    """把文本转成大写。"""
    return {"result": text.upper()}
'''
NO_OUTPUT = StreamText(text="", truncated=False, total_bytes=0)
DRAFT_COLUMNS = (
    "operation",
    "description",
    "source",
    "input_schema",
    "output_schema",
    "config_schema",
    "allowed_domains",
    "memory_mb",
    "side_effect",
)


def text_schema() -> dict[str, Any]:
    """一个必填的字符串参数 text。"""
    return {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "要转换的文本"}},
        "required": ["text"],
        "additionalProperties": False,
    }


def secret_config_schema() -> dict[str, Any]:
    """一个必填的密钥 api_key，一个带默认值的 region，一个可选的整数 limit。"""
    return {
        "type": "object",
        "properties": {
            "api_key": {"type": "string", "title": "API Key", "x-secret": True},
            "region": {"type": "string", "default": "cn"},
            "limit": {"type": "integer"},
        },
        "required": ["api_key", "region"],
    }


def function_tool(**overrides: Any) -> InstalledToolTable:
    """启用中的、还没发布过的函数工具（shared）。"""
    now = utcnow()
    values: dict[str, Any] = {
        "id": new_prefixed_id(TOOL_ID_PREFIX),
        "name": f"Upper {uuid.uuid4().hex[:6]}",
        "description": None,
        "type": ToolType.FUNCTION.value,
        "source": ToolSource.MANUAL.value,
        "status": ToolStatus.ENABLED.value,
        "server_origin": None,
        "server_url_enc": None,
        "server_url_hint": None,
        "auth_kind": AuthKind.NONE.value,
        "auth_header_names": [],
        "secret_enc": None,
        "secret_hint": None,
        "credential_mode": CredentialMode.SHARED.value,
        "timeout_ms": 30_000,
        "max_concurrency": 10,
        "rate_limit_per_minute": 120,
        "sync_status": SyncStatus.OK.value,
        "sync_warnings": [],
        "sync_failures": 0,
        "config": {},
        "secret_hints": {},
        "current_version_id": None,
        "required_config": [],
        "created_by": ADMIN_ID,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    return InstalledToolTable(**(values | overrides))


def _columns(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "operation": "run",
        "description": "把文本转成大写。",
        "source": SOURCE,
        "input_schema": text_schema(),
        "output_schema": None,
        "config_schema": {"type": "object", "properties": {}},
        "allowed_domains": [],
        "memory_mb": 256,
        "side_effect": True,
    }
    return values | overrides


def function_draft(tool: InstalledToolTable, **overrides: Any) -> ToolFunctionDraftTable:
    now = utcnow()
    values: dict[str, Any] = {
        "tool_id": tool.id,
        "updated_by": ADMIN_ID,
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    columns = _columns(**{k: v for k, v in overrides.items() if k in DRAFT_COLUMNS})
    rest = {k: v for k, v in overrides.items() if k not in DRAFT_COLUMNS}
    return ToolFunctionDraftTable(**(values | columns | rest))


def function_version(
    tool: InstalledToolTable, number: int = 1, **overrides: Any
) -> ToolFunctionVersionTable:
    columns = _columns(**{k: v for k, v in overrides.items() if k in DRAFT_COLUMNS})
    rest = {k: v for k, v in overrides.items() if k not in DRAFT_COLUMNS}
    values: dict[str, Any] = {
        "id": new_prefixed_id(FUNCTION_VERSION_ID_PREFIX),
        "tool_id": tool.id,
        "number": number,
        "source_sha256": hashlib.sha256(columns["source"].encode()).hexdigest(),
        "analysis": {"found": True},
        "note": None,
        "created_by": ADMIN_ID,
        "created_at": utcnow(),
    }
    return ToolFunctionVersionTable(**(values | columns | rest))


def function_operation(
    tool: InstalledToolTable, version: ToolFunctionVersionTable
) -> ToolOperationTable:
    """发布写的那一行：定义取版本，复核状态 approved。"""
    now = utcnow()
    definition = {
        "title": version.operation,
        "description": version.description,
        "inputSchema": version.input_schema,
        "outputSchema": version.output_schema,
        "annotations": {},
    }
    digest = definition_hash(definition)
    return ToolOperationTable(
        tool_id=tool.id,
        name=version.operation,
        position=0,
        current_definition=definition,
        current_hash=digest,
        approved_definition=definition,
        approved_hash=digest,
        review_status=ReviewStatus.APPROVED.value,
        enabled=True,
        side_effect=version.side_effect,
        side_effect_source=SideEffectSource.ADMIN.value,
        warnings=[],
        first_seen_at=now,
        last_seen_at=now,
        approved_by=ADMIN_ID,
        approved_at=now,
    )


def published(
    **overrides: Any,
) -> tuple[
    InstalledToolTable, ToolFunctionDraftTable, ToolFunctionVersionTable, ToolOperationTable
]:
    """发布过一次的函数工具：草稿和版本 1 相同。overrides 里草稿、版本的列两边都用。"""
    columns = {k: v for k, v in overrides.items() if k in DRAFT_COLUMNS}
    tool_fields = {k: v for k, v in overrides.items() if k not in DRAFT_COLUMNS}
    tool = function_tool(**tool_fields)
    version = function_version(tool, 1, **columns)
    tool.current_version_id = version.id
    return tool, function_draft(tool, **columns), version, function_operation(tool, version)


def sealed(
    cipher: EnvelopeCipher, column: SecretColumn, row_id: str, values: dict[str, str]
) -> tuple[str, dict[str, str]]:
    """(secret_enc, secret_hints)：工具级的用 TOOL_CREDENTIAL，绑定的用 BINDING_CREDENTIAL。
    cipher 给 LOST_CIPHER 时，存着的密钥解不开，提示照样看得到。"""
    token = encrypt_secret(cipher, column, row_id, function_secrets_plaintext(values))
    return token, function_secret_hints(values)


# ---------------------------------------------------------------- 执行器的替身


def parameter(
    name: str,
    *,
    schema: dict[str, Any] | None = None,
    description: str = "",
    default: Any = None,
    has_default: bool = False,
    default_known: bool = True,
    keyword_only: bool = True,
) -> FunctionParameter:
    return FunctionParameter(
        name=name,
        keyword_only=keyword_only,
        has_default=has_default,
        default=default,
        default_known=has_default and default_known,
        schema=schema,
        description=description,
    )


def analyzed(
    *parameters: FunctionParameter,
    summary: str = "把文本转成大写。",
    found: bool = True,
    has_var_args: bool = False,
    has_positional_only: bool = False,
) -> FunctionAnalyzeResult:
    """analyze 成功；不给参数时是默认代码的签名（一个必填的字符串 text）。"""
    params = parameters or (
        parameter("text", schema={"type": "string"}, description="要转换的文本"),
    )
    analysis = FunctionAnalysis(
        found=found,
        is_async=False,
        parameters=tuple(params),
        takes_ctx=True,
        has_var_args=has_var_args,
        has_positional_only=has_positional_only,
        summary=summary,
    )
    return FunctionAnalyzeResult(
        status="succeeded",
        analysis=analysis,
        error_code=None,
        error_type=None,
        error_message=None,
        traceback=None,
        elapsed_ms=12,
    )


def analyze_failed(
    code: str = "CODE_ERROR",
    error_type: str | None = "SyntaxError",
    message: str = "invalid syntax",
) -> FunctionAnalyzeResult:
    return FunctionAnalyzeResult(
        status="failed",
        analysis=None,
        error_code=code,
        error_type=error_type,
        error_message=message,
        traceback=None,
        elapsed_ms=5,
    )


def run_result(
    status: Literal["succeeded", "failed", "timeout"] = "succeeded",
    *,
    output: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
    output_issues: tuple[OutputIssue, ...] = (),
) -> FunctionRunResult:
    succeeded = status == "succeeded"
    return FunctionRunResult(
        status=status,
        output=(output if output is not None else {"result": "HI"}) if succeeded else None,
        output_issues=output_issues,
        error_code=error_code,
        error_type=error_type,
        error_message=error_message,
        traceback="Traceback: main.py line 3" if error_type else None,
        stdout=StreamText(text="hello", truncated=False, total_bytes=5),
        stderr=NO_OUTPUT,
        elapsed_ms=42,
    )


@dataclass
class FakeFunctionExecutor:
    """FunctionExecutor 的替身。"""

    analysis: FunctionAnalyzeResult = field(default_factory=analyzed)
    result: FunctionRunResult = field(default_factory=run_result)
    runs: list[tuple[FunctionCode, FunctionInvocation]] = field(default_factory=list)
    analyzed_sources: list[str] = field(default_factory=list)
    analyze_timeouts: list[int] = field(default_factory=list)

    async def run(self, code: FunctionCode, invocation: FunctionInvocation) -> FunctionRunResult:
        self.runs.append((code, invocation))
        return self.result

    async def analyze(
        self, source: str, *, request_id: str, timeout_ms: int
    ) -> FunctionAnalyzeResult:
        assert request_id
        self.analyzed_sources.append(source)
        self.analyze_timeouts.append(timeout_ms)
        return self.analysis
