"""analyze（10.3）：读入口的签名和 docstring，按类型注解生成每个参数的 schema 草稿，不调用入口。

- 认得的注解：str、int、float、bool、list[...]、dict、Literal[...]、X | None（Optional[X]），
  Annotated[X, ...] 按 X 算；认不出的参数不给 schema；
- docstring 的第一段是 summary；Google 风格的 Args 一段给每个参数的 description；
- 默认值能转成 JSON、不超过 DEFAULT_MAX_BYTES 时才给。
validate 给运行器用：检查子进程交回来的分析结果，只留认得的字段。
"""

from __future__ import annotations

import inspect
import re
import types
import typing
from collections.abc import Callable

from runner.jsonsafe import (
    ValueProblem,
    check_json_value,
    clean_text,
    clip_chars,
    dumps_compact,
    loads_strict,
    utf8_size,
)
from runner.protocol import (
    CTX_PARAMETER,
    OUTPUT_INVALID,
    OUTPUT_TOO_LARGE,
    AnalysisInfo,
    ParameterInfo,
)

Schema = dict[str, object]
Handler = Callable[[tuple[object, ...], int], Schema | None]

SCALAR_TYPES: dict[type, str] = {str: "string", int: "integer", float: "number", bool: "boolean"}
SCHEMA_MAX_DEPTH = 3  # 可移植子集（10.3）的嵌套上限
ENUM_MAX_VALUES = 100
DEFAULT_MAX_BYTES = 4096
TEXT_MAX_CHARS = 1024  # summary 和每个参数的 description
ARGS_HEADER = re.compile(r"(Args|Arguments|Parameters|Params|参数)\s*[:：]")
ARG_ENTRY = re.compile(r"\*{0,2}(?P<name>[^\W\d]\w*)\s*(?:\([^)]*\))?\s*[:：]\s*(?P<text>.*)")
FLAGS = ("found", "is_async", "takes_ctx", "has_var_args", "has_positional_only")
EMPTY = inspect.Parameter.empty
SKIPPED_KINDS = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)


# ---------------------------------------------------------------- 注解 → schema


def _scalar(annotation: object) -> str | None:
    return SCALAR_TYPES.get(annotation) if isinstance(annotation, type) else None


def _array(args: tuple[object, ...], depth: int) -> Schema:
    items = schema_for(args[0], depth + 1) if args and depth < SCHEMA_MAX_DEPTH else None
    return {"type": "array", "items": items} if items else {"type": "array"}


def _object(args: tuple[object, ...], depth: int) -> Schema:
    return {"type": "object"}


def _enum(args: tuple[object, ...], depth: int) -> Schema | None:
    kinds = {_scalar(type(value)) for value in args}
    if not args or len(args) > ENUM_MAX_VALUES or len(kinds) != 1 or None in kinds:
        return None
    return {"type": kinds.pop(), "enum": list(args)}


def _optional(args: tuple[object, ...], depth: int) -> Schema | None:
    others = [arg for arg in args if arg is not type(None)]
    if len(others) != 1 or len(others) == len(args):
        return None  # 只认 X | None
    return schema_for(others[0], depth)


def _annotated(args: tuple[object, ...], depth: int) -> Schema | None:
    return schema_for(args[0], depth) if args else None


HANDLERS: dict[object, Handler] = {
    list: _array,
    dict: _object,
    typing.Literal: _enum,
    typing.Annotated: _annotated,
    typing.Union: _optional,
    types.UnionType: _optional,
}


def schema_for(annotation: object, depth: int = 1) -> Schema | None:
    """按类型注解推 schema；推不出来时返回 None。depth 是数组的嵌套层数，从 1 起。"""
    scalar = _scalar(annotation)
    if scalar is not None:
        return {"type": scalar}
    origin = annotation if annotation in (list, dict) else typing.get_origin(annotation)
    handler = HANDLERS.get(origin) if origin is not None else None
    return handler(typing.get_args(annotation), depth) if handler else None


# ---------------------------------------------------------------- docstring


def _join(lines: list[str]) -> str:
    """把折行接回去：两边都是 ASCII 时补一个空格，中文之间不补。"""
    text = ""
    for line in lines:
        if text and line and text[-1].isascii() and line[0].isascii():
            text += " "
        text += line
    return text


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _summary(lines: list[str]) -> str:
    paragraph: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or ARGS_HEADER.fullmatch(stripped):
            break
        paragraph.append(stripped)
    return _join(paragraph)


def _arg_descriptions(lines: list[str]) -> dict[str, str]:
    start = next((i for i, line in enumerate(lines) if ARGS_HEADER.fullmatch(line.strip())), -1)
    if start < 0:
        return {}
    header_indent = _indent(lines[start])
    found: dict[str, list[str]] = {}
    current: list[str] | None = None
    entry_indent: int | None = None
    for line in lines[start + 1 :]:
        if not line.strip():
            continue
        indent = _indent(line)
        if indent <= header_indent:
            break
        entry_indent = indent if entry_indent is None else entry_indent
        match = ARG_ENTRY.fullmatch(line.strip()) if indent == entry_indent else None
        if match:
            current = found.setdefault(match["name"], [])
            current.append(match["text"].strip())
        elif current is not None:
            current.append(line.strip())
    return {name: _join([part for part in parts if part]) for name, parts in found.items()}


def split_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """docstring 的第一段，和 Args 一段里每个参数的说明。"""
    if not doc:
        return "", {}
    lines = inspect.cleandoc(doc).splitlines()
    return _summary(lines), _arg_descriptions(lines)


# ---------------------------------------------------------------- 签名


def _text(value: str) -> str:
    return clean_text(clip_chars(value, TEXT_MAX_CHARS))


def _signature(entry: Callable[..., object]) -> inspect.Signature | None:
    try:
        return inspect.signature(entry, eval_str=True)
    except Exception:  # 注解求值失败（NameError 等）：退回不求值，字符串注解当作认不出
        return _plain_signature(entry)


def _plain_signature(entry: Callable[..., object]) -> inspect.Signature | None:
    try:
        return inspect.signature(entry)
    except (TypeError, ValueError):  # 读不到签名，比如部分内置函数
        return None


def _json_default(value: object) -> tuple[bool, object]:
    """默认值能转成合格的 JSON、不超过 DEFAULT_MAX_BYTES 时返回 (True, 值)。"""
    try:
        text = dumps_compact(value)
        if utf8_size(text) > DEFAULT_MAX_BYTES:
            return False, None
        parsed = loads_strict(text)
        check_json_value(parsed)
    except (TypeError, ValueError, RecursionError, ValueProblem):
        return False, None
    return True, parsed


def _parameter_info(parameter: inspect.Parameter, descriptions: dict[str, str]) -> ParameterInfo:
    item: ParameterInfo = {
        "name": parameter.name,
        "keyword_only": parameter.kind is inspect.Parameter.KEYWORD_ONLY,
        "has_default": parameter.default is not EMPTY,
        "description": _text(descriptions.get(parameter.name, "")),
    }
    if item["has_default"]:
        ok, value = _json_default(parameter.default)
        if ok:
            item["default"] = value
    schema = schema_for(parameter.annotation) if parameter.annotation is not EMPTY else None
    if schema is not None:
        item["schema"] = schema
    return item


def _add_parameter(
    info: AnalysisInfo, parameter: inspect.Parameter, descriptions: dict[str, str]
) -> None:
    if parameter.kind in SKIPPED_KINDS:
        info["has_var_args"] = True
    elif parameter.kind is inspect.Parameter.KEYWORD_ONLY and parameter.name == CTX_PARAMETER:
        info["takes_ctx"] = True
    else:
        if parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            info["has_positional_only"] = True
        info["parameters"].append(_parameter_info(parameter, descriptions))


def _blank(found: bool) -> AnalysisInfo:
    return {
        "found": found,
        "is_async": False,
        "parameters": [],
        "takes_ctx": False,
        "has_var_args": False,
        "has_positional_only": False,
        "summary": "",
    }


def analyze(entry: object) -> AnalysisInfo:
    """分析入口；entry 不存在或不能调用时 found 为 False。"""
    if entry is None or not callable(entry):
        return _blank(found=False)
    info = _blank(found=True)
    summary, descriptions = split_docstring(inspect.getdoc(entry))
    info["summary"] = _text(summary)
    info["is_async"] = inspect.iscoroutinefunction(entry)
    signature = _signature(entry)
    for parameter in signature.parameters.values() if signature else ():
        _add_parameter(info, parameter, descriptions)
    return info


# ---------------------------------------------------------------- 运行器的复查


def _invalid(message: str) -> ValueProblem:
    return ValueProblem(OUTPUT_INVALID, f"分析结果不合协议：{message}")


def _flag(data: dict[str, object], name: str) -> bool:
    value = data.get(name)
    if not isinstance(value, bool):
        raise _invalid(f"{name} 要是布尔值")
    return value


def _string(data: dict[str, object], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str):
        raise _invalid(f"{name} 要是字符串")
    return _text(value)


def _checked_parameter(value: object) -> ParameterInfo:
    if not isinstance(value, dict):
        raise _invalid("参数要是对象")
    item: ParameterInfo = {
        "name": _string(value, "name"),
        "keyword_only": _flag(value, "keyword_only"),
        "has_default": _flag(value, "has_default"),
        "description": _string(value, "description"),
    }
    if not item["name"].isidentifier():
        raise _invalid(f"参数名不合法：{item['name']!r}")
    if "default" in value:
        check_json_value(value["default"])
        item["default"] = value["default"]
    schema = value.get("schema")
    if schema is not None:
        if not isinstance(schema, dict):
            raise _invalid("schema 要是对象")
        check_json_value(schema)
        item["schema"] = schema
    return item


def validate(value: object, max_bytes: int) -> AnalysisInfo:
    """检查子进程交回来的分析结果，只留认得的字段；不合格抛 ValueProblem。"""
    if not isinstance(value, dict):
        raise _invalid("要是对象")
    flags = {name: _flag(value, name) for name in FLAGS}
    parameters = value.get("parameters")
    if not isinstance(parameters, list):
        raise _invalid("parameters 要是数组")
    info: AnalysisInfo = {
        "found": flags["found"],
        "is_async": flags["is_async"],
        "parameters": [_checked_parameter(item) for item in parameters],
        "takes_ctx": flags["takes_ctx"],
        "has_var_args": flags["has_var_args"],
        "has_positional_only": flags["has_positional_only"],
        "summary": _string(value, "summary"),
    }
    size = utf8_size(dumps_compact(info))
    if size > max_bytes:
        raise ValueProblem(OUTPUT_TOO_LARGE, f"分析结果有 {size} 字节，超过上限 {max_bytes} 字节")
    return info
