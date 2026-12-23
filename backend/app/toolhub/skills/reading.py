"""read_skill_file 的路径和内容（docs/design/store-v1.md 10.2）。纯函数。

- 路径：/workspace/ 开头的是工作区里的，其余的按技能目录算，只能是目录里有的文件。不合规、在技能
  目录之外、没有这个文件，各有各的说明，交回模型改；
- 内容：文本给前 32 KiB；二进制文件只写类型和大小。是不是文本看开头的 1 MiB：能按 UTF-8 解开、没有
  NUL；
- 工作区里的文件是脚本写的，脚本拿得到密钥，先脱敏再截断。只处理开头的 1 MiB，几十 MiB 的文件不用
  整个找一遍；密钥跨过这一段的末尾时认不出来，所以末尾留出最长的一种写法那么长，不交出去。
"""

from __future__ import annotations

import codecs
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.toolhub.executor.redact import Redactor
from app.toolhub.packages.rules.content import SKILLS_DIRECTORY
from app.toolhub.packages.rules.paths import path_problem as package_path_problem
from app.toolhub.skills.errors import SkillArgumentsError
from app.toolhub.skills.media_types import media_type
from app.toolhub.skills.paths import WORKSPACE_ROOT, path_problem
from app.toolhub.skills.results import clip_bytes, shown_size

__all__ = [
    "TEXT_MAX_BYTES",
    "WINDOW_BYTES",
    "FileView",
    "archive_path",
    "file_view",
    "skill_file_problem",
    "workspace_file_path",
]

TEXT_MAX_BYTES = 32 * 1024
WINDOW_BYTES = 1024 * 1024
_NUL = "\x00"
_PARENT = ".."


# ---------------------------------------------------------------- 路径


def workspace_file_path(path: str) -> str | None:
    """/workspace/ 开头的给出相对工作区的路径，不合规抛 SkillArgumentsError；别的为 None。"""
    root = f"{WORKSPACE_ROOT}/"
    if not path.startswith(root):
        return None
    inside = path.removeprefix(root)
    problem = path_problem(inside)
    if problem is not None:
        raise SkillArgumentsError(f"路径 {path!r} 不合规：{problem}")
    return inside


def skill_file_problem(path: str, content: Mapping[str, Any]) -> str | None:
    """技能目录里能不能读 path；content 是版本行的 skill。"""
    if path.startswith("/") or _PARENT in path.split("/"):
        return f"{path!r} 在技能目录之外；工作区里的文件要写成 {WORKSPACE_ROOT}/ 开头"
    if any(item["path"] == path for item in content["files"]):
        return None
    problem = path_problem(path) or package_path_problem(path)
    if problem is not None:
        return f"路径 {path!r} 不合规：{problem}"
    return f"技能目录里没有文件 {path!r}"


def archive_path(skill_name: str, path: str) -> str:
    """技能目录里的文件在制品里的路径。"""
    return f"{SKILLS_DIRECTORY}/{skill_name}/{path}"


# ---------------------------------------------------------------- 内容


@dataclass(frozen=True, slots=True)
class FileView:
    text: str
    truncated: bool


def _opening_text(content: bytes) -> str | None:
    """开头一段解成的文本，不是文本时为空。最后一个字被切断的，不算编码不对。"""
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        text = decoder.decode(content[:WINDOW_BYTES], final=len(content) <= WINDOW_BYTES)
    except UnicodeDecodeError:
        return None
    return None if _NUL in text else text


def file_view(path: str, content: bytes, redactor: Redactor) -> FileView:
    text = _opening_text(content)
    if text is None:
        size = shown_size(len(content))
        return FileView(f"二进制文件，类型 {media_type(path)}，大小 {size}", truncated=False)
    whole = len(content) <= WINDOW_BYTES
    shown = redactor.text(text) if whole else redactor.head(text)
    clipped, cut = clip_bytes(shown, TEXT_MAX_BYTES)
    return FileView(clipped, truncated=cut or not whole)
