"""工作区里的路径规则（docs/design/store-v1.md 8.2、10.2），和 executor 的 runner/bundle.py 一致。

文件名多半是脚本起的，只查安全要的几条，不查 NFC、层数和忽略大小写重名。平台写进去的（files 参数、
输入文件）另查每一段的长度：沙箱的文件系统一段最多 255 字节，超过的在那边写不出来。
"""

from __future__ import annotations

import re
import unicodedata

__all__ = [
    "INPUTS_PREFIX",
    "OUTPUTS_PREFIX",
    "PATH_MAX_BYTES",
    "SEGMENT_MAX_BYTES",
    "TMP_NAME",
    "WORKSPACE_ROOT",
    "in_tmp",
    "parent_dirs",
    "path_problem",
    "write_problem",
]

WORKSPACE_ROOT = "/workspace"
INPUTS_PREFIX = "inputs/"
OUTPUTS_PREFIX = "outputs/"
TMP_NAME = "tmp"  # /workspace/tmp 是脚本的临时目录，不进快照
PATH_MAX_BYTES = 1024
SEGMENT_MAX_BYTES = 255
_CONTROL_CATEGORY = "Cc"
_DRIVE = re.compile(r"[A-Za-z]:")
_BAD_SEGMENTS = frozenset({"", ".", ".."})


def _utf8_size(text: str) -> int | None:
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:  # 有孤立的代理字符
        return None


def path_problem(path: str) -> str | None:
    """工作区里的相对路径不合规的原因；合规时为 None。"""
    if not path or path.startswith("/"):
        return "不是相对路径"
    if "\\" in path or _DRIVE.match(path):
        return "有反斜杠或盘符"
    if any(unicodedata.category(char) == _CONTROL_CATEGORY for char in path):
        return "有控制字符"
    if _BAD_SEGMENTS.intersection(path.split("/")):
        return "有空段、. 或 .."
    size = _utf8_size(path)
    if size is None:
        return "不能按 UTF-8 编码"
    return f"超过 {PATH_MAX_BYTES} 字节" if size > PATH_MAX_BYTES else None


def write_problem(path: str) -> str | None:
    """平台要写进工作区的路径：比 path_problem 多查每一段的长度，也不能占用临时目录的名字。"""
    problem = path_problem(path)
    if problem is not None:
        return problem
    if path == TMP_NAME:
        return "和临时目录重名"
    if any(len(segment.encode("utf-8")) > SEGMENT_MAX_BYTES for segment in path.split("/")):
        return f"有一段超过 {SEGMENT_MAX_BYTES} 字节"
    return None


def parent_dirs(path: str) -> list[str]:
    """path 的各级上层目录，从外到里：a/b/c 是 a、a/b。"""
    segments = path.split("/")
    return ["/".join(segments[:end]) for end in range(1, len(segments))]


def in_tmp(path: str) -> bool:
    return path.split("/", 1)[0] == TMP_NAME
