"""脚本的参数（docs/design/store-v1.md 8.4、10.2）里 JSON Schema 查不了的几条。纯函数。

- args 是命令行参数：不能有 NUL，每个最多 4 KiB，按 UTF-8 的字节算。executor 也这么查，它拒绝时只能
  说执行服务不可用，所以在这里说清楚是哪一个；
- files 在运行前写进工作区，路径相对 /workspace，规则和快照里的一致（paths.py）；内容合计最多
  256 KiB。

运行时在请用户确认之前先用 script_problem 查一遍：跑不了的脚本不请人确认。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.toolhub.packages.operations import SCRIPT_ARG_MAX_LENGTH, SCRIPT_FILES_MAX_BYTES
from app.toolhub.skills.errors import SkillArgumentsError
from app.toolhub.skills.paths import write_problem

__all__ = ["ScriptInput", "script_input", "script_problem"]

_NUL = "\x00"
_KIB = 1024
_NOT_UTF8 = "有孤立的代理字符"


@dataclass(frozen=True, slots=True)
class ScriptInput:
    args: tuple[str, ...] = field(repr=False)
    files: Mapping[str, bytes] = field(repr=False)  # 工作区里的相对路径 → 内容


def _utf8(text: str) -> bytes | None:
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return None


def _arg_problem(arg: str) -> str | None:
    data = _utf8(arg)
    if data is None:
        return _NOT_UTF8
    if _NUL in arg:
        return "有 NUL 字符"
    return None if len(data) <= SCRIPT_ARG_MAX_LENGTH else f"超过 {SCRIPT_ARG_MAX_LENGTH} 字节"


def _checked_args(args: tuple[str, ...]) -> tuple[str, ...]:
    for position, arg in enumerate(args, start=1):
        problem = _arg_problem(arg)
        if problem is not None:
            raise SkillArgumentsError(f"args 的第 {position} 项{problem}")
    return args


def _content(path: str, text: str) -> bytes:
    problem = write_problem(path)
    if problem is not None:
        raise SkillArgumentsError(f"files 里的路径 {path!r} {problem}")
    data = _utf8(text)
    if data is None:
        raise SkillArgumentsError(f"files 里 {path!r} 的内容{_NOT_UTF8}")
    return data


def script_input(arguments: Mapping[str, Any]) -> ScriptInput:
    """arguments 已经按操作的 inputSchema 查过；不合规抛 SkillArgumentsError。"""
    args = _checked_args(tuple(arguments.get("args", ())))
    files = {path: _content(path, text) for path, text in arguments.get("files", {}).items()}
    if sum(map(len, files.values())) > SCRIPT_FILES_MAX_BYTES:
        raise SkillArgumentsError(f"files 的内容合计超过 {SCRIPT_FILES_MAX_BYTES // _KIB} KiB")
    return ScriptInput(args, files)


def script_problem(arguments: Mapping[str, Any]) -> str | None:
    """script_input 会报的第一个问题，没有时为 None。arguments 同样要先按 inputSchema 查过。"""
    try:
        script_input(arguments)
    except SkillArgumentsError as exc:
        return str(exc)
    return None
