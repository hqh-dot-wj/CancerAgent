"""脚本里的内联元数据（PEP 723）：开头是 `# /// script`、结尾是 `# ///` 的一段注释，内容是 TOML。

PEP 给的参考实现是一条正则，遇到大量没有结尾的开头时耗时是平方级的，所以这里逐行找，结果相同：
一段连续的注释里最多有一块，从第一个开头到最后一个结尾。
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError

_START = re.compile(r"# /// ([a-zA-Z0-9-]+)")
_END = "# ///"
_SCRIPT = "script"


class ScriptMetadataError(ValueError):
    """写法不对，说明给人看。"""


class _Toml(BaseModel):
    requires_python: str | None = Field(default=None, alias="requires-python")
    dependencies: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ScriptMetadata:
    """line 是 `# /// script` 那一行。"""

    line: int
    requires_python: str | None = None
    dependencies: list[str] = field(default_factory=list)


def _comment_runs(lines: list[str]) -> Iterator[tuple[int, list[str]]]:
    """连续的注释行：(第一行的下标, 各行)。"""
    run: list[str] = []
    for index, line in enumerate([*lines, ""]):
        if line == "#" or line.startswith("# "):
            run.append(line)
        elif run:
            yield index - len(run), run
            run = []


def _blocks(lines: list[str]) -> Iterator[tuple[int, str]]:
    """每一块 script：(开头那一行的行号, TOML 原文)。"""
    for first, run in _comment_runs(lines):
        starts = [index for index, line in enumerate(run) if _START.fullmatch(line)]
        ends = [index for index, line in enumerate(run) if line == _END]
        if not starts or not ends or ends[-1] < starts[0]:
            continue
        if run[starts[0]] == f"{_END} {_SCRIPT}":
            content = [line.removeprefix("#").removeprefix(" ") for line in run]
            yield first + starts[0] + 1, "\n".join(content[starts[0] + 1 : ends[-1]])


def _parse(raw: str) -> dict[str, Any]:
    try:
        return tomllib.loads(raw)
    except (ValueError, RecursionError):
        raise ScriptMetadataError("内联元数据不是合法的 TOML") from None


def read_script_metadata(source: str) -> ScriptMetadata | None:
    """没有内联元数据时为空。"""
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks = list(_blocks(lines))
    if not blocks:
        return None
    if len(blocks) > 1:
        raise ScriptMetadataError("有不止一段内联元数据")
    line, raw = blocks[0]
    try:
        found = _Toml.model_validate(_parse(raw))
    except ValidationError:
        message = "内联元数据的 dependencies 要是字符串数组，requires-python 要是字符串"
        raise ScriptMetadataError(message) from None
    return ScriptMetadata(line, found.requires_python, found.dependencies)
