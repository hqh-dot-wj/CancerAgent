"""清单的结构：按 manifest-v1.schema.json 校验（docs/design/store-v1.md 3.7）。

jsonschema 的几个关键字换成自己的写法：
- pattern：Python 的 $ 会放过末尾的一个换行，改成整个匹配；超过 maxLength 的不再匹配；
- uniqueItems：清单里只用在字符串数组上，只比字符串。原来的写法遇到混着写的数组要两两比较；
- required、additionalProperties：每个键单独报一处，位置指到那个键；
- properties：子 schema 为 false 的（这个类型的包不能有的项），原来的写法报问题时不带位置。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from jsonschema.exceptions import ValidationError
from jsonschema.validators import Draft202012Validator, extend

from .issues import IssueLog

IDENTITY_FIELDS = ("id", "version", "type", "displayName", "summary")
_SCHEMA_PATH = Path(__file__).parent / "manifest-v1.schema.json"
_MISSING = object()

_TYPES = {
    "object": "要是一个对象",
    "array": "要是一个数组",
    "string": "要是字符串",
    "integer": "要是整数",
    "boolean": "要是 true 或 false",
}
_LIMITS = {
    "const": "只能是 {}",
    "minLength": "至少 {} 个字符",
    "maxLength": "最多 {} 个字符",
    "minItems": "至少 {} 项",
    "maxItems": "最多 {} 项",
    "minimum": "不能小于 {}",
    "maximum": "不能大于 {}",
}
# 格式比较长的几项直接说要写成什么样，其余的给出正则
_FORMATS = {
    "/id": "要写成「命名空间/名称」，命名空间是反向域名，如 com.example/text-tools",
    "/version": "要是 SemVer 2.0，不带构建信息，如 1.2.0、1.2.0-rc.1",
    "/homepage": "要是 https 地址",
    "/entry": "要写成「模块:函数」，如 text_tools.count:run",
    "/path": "要是 scripts/ 下的 .py 文件",
}


def pointer(*tokens: object) -> str:
    """JSON Pointer（RFC 6901）。"""
    escaped = (str(token).replace("~", "~0").replace("/", "~1") for token in tokens)
    return "".join(f"/{token}" for token in escaped)


# ---------------------------------------------------------------- 自己的关键字


type _Found = Iterator[ValidationError]


def _pattern(_: Any, pattern: str, value: Any, schema: Mapping[str, Any]) -> _Found:
    if not isinstance(value, str) or len(value) > schema.get("maxLength", len(value)):
        return
    if re.fullmatch(pattern, value) is None:
        yield ValidationError(f"要符合 {pattern}")


def _unique(_: Any, wanted: bool, value: Any, __: Mapping[str, Any]) -> _Found:
    strings = [item for item in value if isinstance(item, str)] if isinstance(value, list) else []
    if wanted and len(set(strings)) != len(strings):
        yield ValidationError("不能有重复的项")


def _required(_: Any, names: list[str], value: Any, __: Mapping[str, Any]) -> _Found:
    if isinstance(value, dict):
        for name in names:
            if name not in value:
                yield ValidationError("缺少这一项", path=(name,))


def _closed(_: Any, allowed: bool, value: Any, schema: Mapping[str, Any]) -> _Found:
    if isinstance(value, dict) and not allowed:
        for name in value:
            if name not in schema.get("properties", {}):
                yield ValidationError("不认识的字段", path=(name,))


def _properties(validator: Any, known: Mapping[str, Any], value: Any, _: Any) -> _Found:
    for name in known if isinstance(value, dict) else ():
        if name not in value:
            continue
        if known[name] is False:
            yield ValidationError("这个类型的包不能有这一项", path=(name,))
        else:
            yield from validator.descend(value[name], known[name], path=name, schema_path=name)


_KEYWORDS: Mapping[str, Callable[..., _Found]] = {
    "pattern": _pattern,
    "uniqueItems": _unique,
    "required": _required,
    "additionalProperties": _closed,
    "properties": _properties,
}


def _validators() -> tuple[Any, Any]:
    """整份清单的，和只看标识包的几个字段的。"""
    schema = json.loads(_SCHEMA_PATH.read_text("utf-8"))
    identity = {
        "$defs": schema["$defs"],
        "type": "object",
        "required": list(IDENTITY_FIELDS),
        "properties": {name: schema["properties"][name] for name in IDENTITY_FIELDS},
    }
    # jsonschema 的类型存根没有给 extend 标类型
    customized: Callable[..., Any] = extend
    strict = customized(Draft202012Validator, _KEYWORDS)
    return strict(schema), strict(identity)


_MANIFEST, _IDENTITY = _validators()


# ---------------------------------------------------------------- 校验的结果


class CheckedManifest:
    """查过结构的清单。at 和 each 只给出没有结构问题的值，后面的规则不用再判断类型。"""

    def __init__(self, value: Any, log: IssueLog, *, identity_only: bool = False) -> None:
        self.value = value
        self._refused: set[str] = set()
        validator = _IDENTITY if identity_only else _MANIFEST
        for error in validator.iter_errors(value):
            where = pointer(*error.absolute_path)
            self._refused.add(where)
            log.add_manifest(where, _message(error, where))
            if log.full:
                break

    def at(self, *tokens: str | int) -> Any:
        """某个位置的值。没有这一项，或者它自己、它的上级有问题时为空。"""
        value = self.value
        for depth, token in enumerate(tokens):
            value = _child(value, token)
            if value is _MISSING or pointer(*tokens[: depth + 1]) in self._refused:
                return None
        return value

    def each(self, *tokens: str | int) -> Iterator[tuple[int, Any]]:
        """数组里没有问题的项和它们的下标。"""
        for index in range(len(self.at(*tokens) or ())):
            item = self.at(*tokens, index)
            if item is not None:
                yield index, item


def _child(value: Any, token: str | int) -> Any:
    if isinstance(token, int):
        return value[token] if isinstance(value, list) and token < len(value) else _MISSING
    return value.get(token, _MISSING) if isinstance(value, dict) else _MISSING


def _message(error: ValidationError, where: str) -> str:
    keyword = error.validator
    wanted: Any = error.validator_value
    if keyword == "type":
        return _TYPES[wanted]
    if keyword == "enum":
        return f"只能是 {'、'.join(str(item) for item in wanted)} 之一"
    if keyword == "pattern":
        return _FORMATS.get(f"/{where.rpartition('/')[2]}", error.message)
    template = _LIMITS.get(str(keyword))
    return error.message if template is None else template.format(wanted)
