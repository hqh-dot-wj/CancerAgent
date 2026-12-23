"""包和工作区共用的部分：路径规则、不合规时的异常（docs/design/store-v1.md 3.5、8.2）。

executor 校验请求里的脚本路径、核对结果帧里的变化时用的是同一套规则。
- 包内路径照 3.5 全部查：仓库和平台已经查过一遍，这里是解包前的最后一道；
- 工作区里的文件名是脚本起的，只查安全要的几条，不查 NFC、层数、每段 100 字节和忽略大小写重名：
  脚本在 Linux 上写得出这样的名字，拦下来只会让正常的脚本丢了产出。
"""

from __future__ import annotations

import re
import unicodedata

PACKAGE_MAX_DEPTH = 8  # 段数，含文件名
PACKAGE_SEGMENT_MAX_BYTES = 100
WORKSPACE_PATH_MAX_BYTES = 1024  # 整条路径；每段的上限（255 字节）由文件系统管
CONTROL_CATEGORY = "Cc"
DRIVE = re.compile(r"[A-Za-z]:")


class BundleError(Exception):
    """包或工作区不合规，这次执行不成立：运行器照常写失败的结果帧。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def shown(path: str) -> str:
    """错误说明里的路径，带引号；控制字符和编不了码的字符转义，能打印的都留原样。

    路径里可能有密钥。说明出帧前先脱敏再截断（outcome.finish_failure），所以这里不截短、不改写：
    只剩半截的、换了写法的密钥，后面就认不出来了。
    """
    text = "".join(char if char.isprintable() else ascii(char)[1:-1] for char in path)
    return f"'{text}'"


def _utf8_size(text: str) -> int | None:
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:  # 文件名不是合法的 UTF-8，读出来是单独的代理字符
        return None


def _unsafe(path: str) -> str | None:
    """两种路径都不许有的。"""
    if not path or path.startswith("/"):
        return "不是相对路径"
    if "\\" in path or DRIVE.match(path):
        return "有反斜杠或盘符"
    if any(unicodedata.category(char) == CONTROL_CATEGORY for char in path):
        return "有控制字符"
    if any(segment in ("", ".", "..") for segment in path.split("/")):
        return "有空段、. 或 .."
    return "不能按 UTF-8 编码" if _utf8_size(path) is None else None


def package_path_problem(path: str) -> str | None:
    """包内路径不合规的原因；合规时返回 None。目录的末尾斜杠先去掉再传进来。"""
    problem = _unsafe(path)
    if problem is not None:
        return problem
    if unicodedata.normalize("NFC", path) != path:
        return "不是 NFC"
    segments = path.split("/")
    if len(segments) > PACKAGE_MAX_DEPTH:
        return f"超过 {PACKAGE_MAX_DEPTH} 层"
    if any((_utf8_size(segment) or 0) > PACKAGE_SEGMENT_MAX_BYTES for segment in segments):
        return f"有一段超过 {PACKAGE_SEGMENT_MAX_BYTES} 字节"
    return None


def workspace_path_problem(path: str) -> str | None:
    """工作区里的路径不合规的原因；合规时返回 None。"""
    problem = _unsafe(path)
    if problem is not None:
        return problem
    if (_utf8_size(path) or 0) > WORKSPACE_PATH_MAX_BYTES:
        return f"超过 {WORKSPACE_PATH_MAX_BYTES} 字节"
    return None


def parent_dirs(path: str) -> list[str]:
    """path 的各级上层目录，从外到里：a/b/c 是 a、a/b。"""
    segments = path.split("/")
    return ["/".join(segments[:end]) for end in range(1, len(segments))]
