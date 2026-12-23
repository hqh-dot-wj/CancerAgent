"""函数工具的试运行和「从代码生成」（docs/design/executor-v1.md 10.3、10.6、10.8）。

试运行在真实的沙箱里跑草稿或当前版本，资源限制、出网规则和正式调用一样：
- target 是 current 而还没发布过，409 FUNCTION_NOT_PUBLISHED；参数按目标的 input_schema 校验，
  不合 400 FUNCTION_ARGUMENTS_INVALID；
- 配置：默认用工具级的（shared）；请求里的 config 整份覆盖这一次，secrets 逐项覆盖；per_binding
  的工具只用请求里给的。按目标的 config_schema 校验，不合或缺必填项 400 FUNCTION_CONFIG_INVALID，
  密钥短于 8 个字符 400 SECRET_TOO_SHORT；没填、带 default 的项用 default；只把 config_schema
  里有的项交给沙箱；
- 超时取工具的 timeout_ms，request_id 每次新生成；执行服务不可用 503 EXECUTOR_UNAVAILABLE；用户
  代码出错、超时、输出不合 output_schema 都照常 200，结果里带错误码；
- 审计 toolhub.function.test 用 record_detached，成功失败都记；摘要只有目标、状态、错误码和耗时，
  不放参数、输出和配置。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from app.core.audit import AuditOutcome
from app.core.errors import AppError
from app.toolhub.admin.context import AdminContext, toolhub_event
from app.toolhub.admin.function_analysis import (
    analyze_or_fail,
    analyze_out,
    is_executor_down,
    new_request_id,
    require_executor,
)
from app.toolhub.admin.function_schema import KIB, Issue, pointer
from app.toolhub.admin.function_tools import (
    TEST_ACTION,
    current_version,
    require_draft,
    require_function_tool,
)
from app.toolhub.admin.function_values import (
    CONFIG_PATH,
    SECRETS_PATH,
    ConfigItems,
    check_values,
    config_items,
    normalized_config,
    open_secrets,
    value_issues,
)
from app.toolhub.admin.tools_service import tool_target
from app.toolhub.enums import CredentialMode
from app.toolhub.errors import (
    executor_unavailable,
    function_analyze_failed,
    function_arguments_invalid,
    function_config_invalid,
    function_not_published,
)
from app.toolhub.execution.function_runs import FunctionCode, FunctionInvocation, FunctionRunResult
from app.toolhub.execution.schema_run import escape_token
from app.toolhub.execution.schemas import schema_issues
from app.toolhub.execution.secrets import SecretColumn
from app.toolhub.function_rules import required_config_names
from app.toolhub.function_tables import (
    FUNCTION_SOURCE_MAX_BYTES,
    ToolFunctionDraftTable,
    ToolFunctionVersionTable,
)
from app.toolhub.schemas.functions import (
    FunctionAnalyzeIn,
    FunctionAnalyzeOut,
    FunctionTestIn,
    FunctionTestOut,
    SchemaIssueOut,
    StreamTextOut,
)
from app.toolhub.service import StreamText
from app.toolhub.tables import InstalledToolTable

__all__ = ["analyze_source", "test_function"]

ARGUMENT_ISSUES_MAX = 20
CURRENT_TARGET = "current"
SUCCEEDED = "succeeded"
_SOURCE_TOO_LARGE = f"代码最多 {FUNCTION_SOURCE_MAX_BYTES // KIB} KiB（按 UTF-8 算）"

type FunctionTarget = ToolFunctionDraftTable | ToolFunctionVersionTable


async def analyze_source(
    ctx: AdminContext, tool_id: str, data: FunctionAnalyzeIn
) -> FunctionAnalyzeOut:
    """不保存；生成的 schema 和说明只当草稿填进编辑器。"""
    await require_function_tool(ctx, tool_id)
    if len(data.source.encode("utf-8")) > FUNCTION_SOURCE_MAX_BYTES:
        raise function_analyze_failed(_SOURCE_TOO_LARGE, [Issue("/source", _SOURCE_TOO_LARGE)])
    return analyze_out(await analyze_or_fail(ctx, data.source))


# ---------------------------------------------------------------- 试运行


async def _target(ctx: AdminContext, tool: InstalledToolTable, target: str) -> FunctionTarget:
    if target != CURRENT_TARGET:
        return await require_draft(ctx, tool)
    version = await current_version(ctx, tool)
    if version is None:
        raise function_not_published()
    return version


def _check_arguments(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
    issues = schema_issues(schema, arguments, limit=ARGUMENT_ISSUES_MAX)
    if issues:
        shown = [Issue(f"{pointer('arguments')}{item.path}", item.message) for item in issues]
        raise function_arguments_invalid(shown)


def _stored_values(
    ctx: AdminContext, tool: InstalledToolTable
) -> tuple[Mapping[str, Any], dict[str, str]]:
    """工具级的配置和密钥；per_binding 的工具没有。"""
    if tool.credential_mode == CredentialMode.PER_BINDING:
        return {}, {}
    if tool.secret_enc is None:
        return tool.config, {}
    cipher = ctx.require_cipher()
    return tool.config, open_secrets(cipher, SecretColumn.TOOL_CREDENTIAL, tool.id, tool.secret_enc)


def _missing_issues(
    items: ConfigItems,
    schema: Mapping[str, Any],
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
) -> list[Issue]:
    issues: list[Issue] = []
    for name in required_config_names(schema):
        if name in config or name in secrets:
            continue
        base = SECRETS_PATH if name in items.secret else CONFIG_PATH
        issues.append(Issue(f"{base}/{escape_token(name)}", "必填，还没有值"))
    return issues


def _run_values(
    ctx: AdminContext, tool: InstalledToolTable, schema: Mapping[str, Any], data: FunctionTestIn
) -> tuple[dict[str, Any], dict[str, str]]:
    """这一次交给沙箱的 (非密钥配置, 密钥)。"""
    items = config_items(schema)
    check_values(items, data.config or {}, data.secrets or {})
    stored_config, stored_secrets = _stored_values(ctx, tool)
    if data.config is not None:
        config = normalized_config(items, data.config)
    else:
        config = {name: value for name, value in stored_config.items() if name in items.plain}
    secrets = {name: value for name, value in stored_secrets.items() if name in items.secret}
    secrets |= {name: value.get_secret_value() for name, value in (data.secrets or {}).items()}
    config = items.defaults() | config
    issues = value_issues(items, config, CONFIG_PATH) + _missing_issues(
        items, schema, config, secrets
    )
    if issues:
        raise function_config_invalid(issues)
    return config, secrets


async def _run(
    ctx: AdminContext, tool: InstalledToolTable, data: FunctionTestIn
) -> FunctionRunResult:
    target = await _target(ctx, tool, data.target)
    _check_arguments(target.input_schema, data.arguments)
    config, secrets = _run_values(ctx, tool, target.config_schema, data)
    executor = require_executor(ctx)
    code = FunctionCode(
        source=target.source,
        memory_mb=target.memory_mb,
        allowed_domains=tuple(target.allowed_domains),
        output_schema=target.output_schema,
    )
    invocation = FunctionInvocation(
        arguments=data.arguments,
        timeout_ms=tool.timeout_ms,
        request_id=new_request_id(),
        config=config,
        secrets=secrets,
    )
    result = await executor.run(code, invocation)
    if is_executor_down(result.error_code):
        raise executor_unavailable()
    return result


def _stream(text: StreamText) -> StreamTextOut:
    return StreamTextOut(text=text.text, truncated=text.truncated, total_bytes=text.total_bytes)


def _message(result: FunctionRunResult) -> str | None:
    """用户代码抛的异常写成「异常类型：消息」，同正式调用（10.5）。"""
    if result.error_type and result.error_message:
        return f"{result.error_type}：{result.error_message}"
    return result.error_message


def _test_out(result: FunctionRunResult) -> FunctionTestOut:
    return FunctionTestOut(
        status=result.status,
        output=dict(result.output) if result.output is not None else None,
        output_issues=[
            SchemaIssueOut(path=item.path, message=item.message) for item in result.output_issues
        ],
        error_code=result.error_code,
        error_message=_message(result),
        traceback=result.traceback,
        stdout=_stream(result.stdout),
        stderr=_stream(result.stderr),
        elapsed_ms=result.elapsed_ms,
    )


async def _record(
    ctx: AdminContext,
    tool: InstalledToolTable,
    summary: dict[str, Any],
    error_code: str | None,
) -> None:
    """独立事务写入：试运行不改库，请求的事务里没有别的要一起提交的。"""
    succeeded = summary.get("status") == SUCCEEDED
    event = dataclasses.replace(
        toolhub_event(ctx, TEST_ACTION, tool_target(tool), summary),
        outcome=AuditOutcome.SUCCESS if succeeded else AuditOutcome.FAILURE,
        error_code=error_code,
    )
    await ctx.audit.record_detached(event)


async def test_function(ctx: AdminContext, tool_id: str, data: FunctionTestIn) -> FunctionTestOut:
    tool = await require_function_tool(ctx, tool_id)
    try:
        result = await _run(ctx, tool, data)
    except AppError as exc:
        await _record(ctx, tool, {"target": data.target, "status": "rejected"}, exc.code)
        raise
    summary = {
        "target": data.target,
        "status": result.status,
        "error_code": result.error_code,
        "elapsed_ms": result.elapsed_ms,
    }
    await _record(ctx, tool, summary, result.error_code)
    return _test_out(result)
