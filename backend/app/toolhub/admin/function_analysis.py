"""analyze 的调用和结果（docs/design/executor-v1.md 10.3）：从代码生成 schema 草稿，发布时核对签名。

- 经 AdminContext.functions（FunctionExecutor）在断网的沙箱里导入代码、读 main 的签名；没装配、
  连不上、沙箱忙或出错时 503 EXECUTOR_UNAVAILABLE，不当作用户代码的错；
- 导入就出错（语法错误、顶层代码抛异常或超时）400 FUNCTION_ANALYZE_FAILED，detail 是
  「异常类型：消息」；没有可以调用的 main 400 FUNCTION_SIGNATURE_MISMATCH；
- 生成的 input_schema 草稿：additionalProperties: false；没有默认值的参数进 required；每个参数的
  schema 取 analyze 推出来的，加上 docstring 里的说明和能转成 JSON 的默认值；推不出来的给空
  schema 并提示，要人手写；
- 发布时核对：除 ctx 以外的参数正好是 properties 的键，没有默认值的正好是 required，没有仅位置
  参数、*args、**kwargs。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from app.toolhub.admin.context import AdminContext
from app.toolhub.admin.function_schema import Issue, pointer
from app.toolhub.errors import (
    executor_unavailable,
    function_analyze_failed,
    function_signature_mismatch,
)
from app.toolhub.execution.function_runs import (
    FUNCTION_ENTRY,
    FunctionAnalysis,
    FunctionAnalyzeResult,
    FunctionExecutor,
    FunctionParameter,
)
from app.toolhub.schemas.functions import FunctionAnalyzeOut

__all__ = [
    "ANALYZE_TIMEOUT_MS",
    "EXECUTOR_DOWN_CODES",
    "analysis_json",
    "analyze_or_fail",
    "analyze_out",
    "is_executor_down",
    "new_request_id",
    "require_executor",
    "signature_issues",
]

ANALYZE_TIMEOUT_MS = 10_000
MS_PER_SECOND = 1000
DETAIL_MAX_LENGTH = 500
# executor 的这几个错误码是执行服务自己的问题（5.7），连不上时 FunctionRunner 也报 SANDBOX_ERROR
EXECUTOR_DOWN_CODES = frozenset(
    {"SANDBOX_BUSY", "SANDBOX_ERROR", "ISOLATION_UNAVAILABLE", "RUNNER_ERROR", "EXECUTOR_ERROR"}
)
TIMEOUT_CODE = "TIMEOUT"
_SOURCE = "/source"
_PROPERTIES = pointer("input_schema", "properties")
_REQUIRED = pointer("input_schema", "required")


def is_executor_down(code: str | None) -> bool:
    return code in EXECUTOR_DOWN_CODES


def require_executor(ctx: AdminContext) -> FunctionExecutor:
    if ctx.functions is None:
        raise executor_unavailable("执行服务没有装配")
    return ctx.functions


def new_request_id() -> str:
    """试运行、analyze 的 request_id：每次新生成，用户代码从 ctx 读到的幂等键就是它。"""
    return uuid.uuid4().hex


def _shorten(text: str) -> str:
    if len(text) <= DETAIL_MAX_LENGTH:
        return text
    return text[: DETAIL_MAX_LENGTH - 1] + "…"


def _failure_detail(result: FunctionAnalyzeResult) -> str:
    """「异常类型：消息」；超时、资源超限这类没有异常的，写错误码对应的说明。"""
    if result.error_type and result.error_message:
        return _shorten(f"{result.error_type}：{result.error_message}")
    if result.error_code == TIMEOUT_CODE:
        seconds = ANALYZE_TIMEOUT_MS // MS_PER_SECOND
        return f"导入超时：模块顶层的代码 {seconds} 秒内没有跑完"
    text = result.error_message or result.error_type or result.error_code or "导入失败"
    return _shorten(text)


async def analyze_or_fail(ctx: AdminContext, source: str) -> FunctionAnalysis:
    """跑一次 analyze；入口不存在、导入出错、执行服务不可用都抛出，成功时返回签名。"""
    executor = require_executor(ctx)
    result = await executor.analyze(
        source, request_id=new_request_id(), timeout_ms=ANALYZE_TIMEOUT_MS
    )
    if is_executor_down(result.error_code):
        raise executor_unavailable()
    if result.status != "succeeded" or result.analysis is None:
        detail = _failure_detail(result)
        raise function_analyze_failed(detail, [Issue(_SOURCE, detail)])
    if not result.analysis.found:
        message = f"没有找到可以调用的 {FUNCTION_ENTRY}"
        raise function_signature_mismatch([Issue(_SOURCE, message)])
    return result.analysis


# ---------------------------------------------------------------- 从代码生成


def _plain(value: object) -> Any:
    """转成能存进 JSON 的普通 dict、list（analyze 给的可能是只读映射、元组）。"""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def _parameter_schema(parameter: FunctionParameter, warnings: list[str]) -> dict[str, Any]:
    name = parameter.name
    schema: dict[str, Any] = _plain(parameter.schema) if parameter.schema else {}
    if not schema:
        warnings.append(f"参数 {name} 的类型注解认不出来，要手写它的 schema")
    if parameter.description:
        schema["description"] = parameter.description
    # 默认值 None 不写：X | None 的 schema 只有 X，可选参数不传就是 None
    if parameter.has_default and parameter.default_known and parameter.default is not None:
        schema["default"] = _plain(parameter.default)
    elif parameter.has_default and not parameter.default_known:
        warnings.append(f"参数 {name} 的默认值不能转成 JSON，没有写进 schema")
    return schema


def _signature_warnings(analysis: FunctionAnalysis) -> list[str]:
    warnings = []
    if analysis.has_positional_only:
        warnings.append(f"{FUNCTION_ENTRY} 有仅位置参数，发布时会被拒绝：参数都写在 * 后面")
    if analysis.has_var_args:
        warnings.append(f"{FUNCTION_ENTRY} 有 *args 或 **kwargs，发布时会被拒绝")
    return warnings


def analyze_out(analysis: FunctionAnalysis) -> FunctionAnalyzeOut:
    warnings: list[str] = []
    properties = {
        parameter.name: _parameter_schema(parameter, warnings) for parameter in analysis.parameters
    }
    schema = {
        "type": "object",
        "properties": properties,
        "required": [p.name for p in analysis.parameters if not p.has_default],
        "additionalProperties": False,
    }
    return FunctionAnalyzeOut(
        description=analysis.summary or None,
        input_schema=schema,
        warnings=warnings + _signature_warnings(analysis),
    )


def analysis_json(analysis: FunctionAnalysis) -> dict[str, Any]:
    """存进 tool_function_version.analysis 的对象。"""
    parameters = [
        {
            "name": item.name,
            "keyword_only": item.keyword_only,
            "has_default": item.has_default,
            "default_known": item.default_known,
            "default": _plain(item.default) if item.default_known else None,
            "schema": _plain(item.schema) if item.schema is not None else None,
            "description": item.description,
        }
        for item in analysis.parameters
    ]
    return {
        "found": analysis.found,
        "is_async": analysis.is_async,
        "takes_ctx": analysis.takes_ctx,
        "has_var_args": analysis.has_var_args,
        "has_positional_only": analysis.has_positional_only,
        "summary": analysis.summary,
        "parameters": parameters,
    }


# ---------------------------------------------------------------- 发布时核对签名


def _names(raw: object) -> set[str]:
    if isinstance(raw, Mapping):
        return {str(key) for key in raw}
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        return {item for item in raw if isinstance(item, str)}
    return set()


def signature_issues(analysis: FunctionAnalysis, input_schema: Mapping[str, Any]) -> list[Issue]:
    """签名和 input_schema 的差异；路径相对草稿。"""
    parameters = {item.name for item in analysis.parameters}
    without_default = {item.name for item in analysis.parameters if not item.has_default}
    properties = _names(input_schema.get("properties"))
    required = _names(input_schema.get("required"))
    issues = [
        Issue(_PROPERTIES, f"{FUNCTION_ENTRY} 有参数 {name}，input_schema 里没有")
        for name in sorted(parameters - properties)
    ]
    issues += [
        Issue(pointer("input_schema", "properties", name), f"{FUNCTION_ENTRY} 没有参数 {name}")
        for name in sorted(properties - parameters)
    ]
    issues += [
        Issue(_REQUIRED, f"参数 {name} 没有默认值，要写进 required")
        for name in sorted(without_default - required)
    ]
    issues += [
        Issue(_REQUIRED, f"参数 {name} 有默认值，不能写进 required")
        for name in sorted((required & parameters) - without_default)
    ]
    if analysis.has_positional_only:
        issues.append(Issue(_SOURCE, f"{FUNCTION_ENTRY} 不能有仅位置参数"))
    if analysis.has_var_args:
        issues.append(Issue(_SOURCE, f"{FUNCTION_ENTRY} 不能有 *args 或 **kwargs"))
    return issues
