"""清单里的操作和脚本转成工具的操作定义（docs/design/store-v1.md 7.1、10.2）。纯函数。

- 函数包的操作：定义的写法和后台编写的函数工具一样（function_publish.operation_definition）；
- 技能包的脚本：参数固定是 {args, files}，由 run_skill_script 传进来。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

SCRIPT_ARGS_MAX = 64
SCRIPT_ARG_MAX_LENGTH = 4096
SCRIPT_FILES_MAX = 10
SCRIPT_FILES_MAX_BYTES = 256 * 1024
_FILE_PATH_MAX_LENGTH = 1024

SCRIPT_INPUT_SCHEMA: Mapping[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "args": {
            "type": "array",
            "maxItems": SCRIPT_ARGS_MAX,
            "items": {"type": "string", "maxLength": SCRIPT_ARG_MAX_LENGTH},
            "description": "命令行参数",
        },
        "files": {
            "type": "object",
            "maxProperties": SCRIPT_FILES_MAX,
            "propertyNames": {"minLength": 1, "maxLength": _FILE_PATH_MAX_LENGTH},
            "additionalProperties": {"type": "string"},
            "description": "运行前写进工作区的文本文件：相对路径到内容",
        },
    },
}


@dataclass(frozen=True, slots=True)
class PackageOperation:
    """position 从 0 起，按清单里的顺序。"""

    name: str
    position: int
    definition: dict[str, Any]
    side_effect: bool


def _definition(
    name: str, description: str, input_schema: Any, output_schema: Any
) -> dict[str, Any]:
    return {
        "title": name,
        "description": description,
        "inputSchema": input_schema,
        "outputSchema": output_schema,
        "annotations": {},
    }


def _function_operation(position: int, item: Mapping[str, Any]) -> PackageOperation:
    definition = _definition(
        item["name"], item["description"], item["inputSchema"], item.get("outputSchema")
    )
    return PackageOperation(item["name"], position, definition, item.get("sideEffect", True))


def _script_operation(position: int, item: Mapping[str, Any]) -> PackageOperation:
    schema = dict(SCRIPT_INPUT_SCHEMA)
    definition = _definition(item["name"], item.get("description", ""), schema, None)
    return PackageOperation(item["name"], position, definition, item.get("sideEffect", True))


def package_operations(manifest: Mapping[str, Any]) -> tuple[PackageOperation, ...]:
    """manifest 是校验过的清单原文。"""
    if manifest["type"] == "function":
        items = manifest["operations"]
        return tuple(_function_operation(index, item) for index, item in enumerate(items))
    scripts = manifest["skill"].get("scripts", [])
    return tuple(_script_operation(index, item) for index, item in enumerate(scripts))
