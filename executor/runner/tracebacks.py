"""只留用户代码的 traceback（5.4）：去掉运行器自己的帧和导入机制的帧，最多 TRACEBACK_MAX_BYTES。

用户代码的第一帧之前的帧（运行器、importlib、asyncio.run 的外层）都去掉；之后的帧照留，
包括用户代码调用的库。带包的执行（store-v1.md 8.2）只留包里的帧，路径写成包内路径。
超长时每行先截短，再从前往后去掉整行，留最内层的帧和异常本身。
先脱敏，后截断（第 7 节）：整段脱敏之后再截，截断处断开的密钥不会露出前半段。
"""

from __future__ import annotations

import os
import traceback

from runner.jsonsafe import clean_text, clip_chars, utf8_size
from runner.protocol import TRACEBACK_MAX_BYTES
from runner.redact import NO_REDACTION, Redactor

RUNNER_DIR = os.path.normcase(os.path.dirname(os.path.abspath(__file__)))
FROZEN_PREFIX = "<frozen "
LINE_MAX_CHARS = 1000
OMITTED = "  …\n"  # 去掉前面若干行时留的记号
CHAIN_LIMIT = 16  # 异常链（cause、context、异常组）最多处理这么多个


def _normalized(filename: str) -> str:
    return os.path.normcase(os.path.abspath(filename))


def _is_runner_frame(filename: str) -> bool:
    if filename.startswith(FROZEN_PREFIX):
        return True
    path = _normalized(filename)
    return path == RUNNER_DIR or path.startswith(RUNNER_DIR + os.sep)


def _user_frames(stack: traceback.StackSummary, source_path: str) -> traceback.StackSummary:
    """用户代码的第一帧及其后的帧。栈上没有用户代码的帧（比如语法错）时一帧不留，只剩异常本身。"""
    frames = [frame for frame in stack if not _is_runner_frame(frame.filename)]
    source = _normalized(source_path)
    is_user = (i for i, frame in enumerate(frames) if _normalized(frame.filename) == source)
    return traceback.StackSummary.from_list(frames[next(is_user, len(frames)) :])


def _inside(filename: str, package_dir: str) -> str | None:
    """filename 在包里时返回包内路径（src/app/main.py），不在时返回 None。"""
    base = os.path.abspath(package_dir) + os.sep
    path = os.path.abspath(filename)
    if not os.path.normcase(path).startswith(os.path.normcase(base)):
        return None
    return path[len(base) :].replace(os.sep, "/")


def _package_frames(stack: traceback.StackSummary, package_dir: str) -> traceback.StackSummary:
    """只留包里的帧，路径换成包内路径。源码行在换之前就已经读出来了（lookup_lines）。"""
    kept = []
    for frame in stack:
        path = _inside(frame.filename, package_dir)
        if path is not None:
            frame.filename = path
            kept.append(frame)
    return traceback.StackSummary.from_list(kept)


def _strip_to_package(item: traceback.TracebackException, package_dir: str) -> None:
    item.stack = _package_frames(item.stack, package_dir)
    filename = getattr(item, "filename", None)  # 语法错误自己带着文件名
    if isinstance(filename, str):
        item.filename = _inside(filename, package_dir) or filename


def _chain(root: traceback.TracebackException) -> list[traceback.TracebackException]:
    """异常链上的每一个：cause、context、异常组里的子异常。"""
    seen: list[traceback.TracebackException] = []
    pending = [root]
    while pending and len(seen) < CHAIN_LIMIT:
        item = pending.pop()
        if any(item is other for other in seen):
            continue
        seen.append(item)
        pending.extend(e for e in (item.__cause__, item.__context__) if e is not None)
        pending.extend(item.exceptions or ())
    return seen


def clip_traceback(text: str, max_bytes: int = TRACEBACK_MAX_BYTES) -> str:
    """每行最多 LINE_MAX_CHARS 个字符；总长超了就从前往后去掉整行。"""
    lines = [clip_chars(line, LINE_MAX_CHARS) + "\n" for line in text.splitlines()]
    if sum(utf8_size(line) for line in lines) <= max_bytes:
        return "".join(lines)
    kept: list[str] = []
    budget = max_bytes - utf8_size(OMITTED)
    for line in reversed(lines):
        budget -= utf8_size(line)
        if budget < 0:
            break
        kept.append(line)
    return OMITTED + "".join(reversed(kept))


def format_user_traceback(
    exc: BaseException,
    source_path: str,
    redactor: Redactor = NO_REDACTION,
    *,
    package_dir: str = "",
) -> str:
    """只含用户代码帧的 traceback 文本，脱敏后截断。

    source_path 是用户代码的文件；给了 package_dir 时改成只留这个目录里的帧。
    """
    root = traceback.TracebackException.from_exception(exc)
    for item in _chain(root):
        if package_dir:
            _strip_to_package(item, package_dir)
        else:
            item.stack = _user_frames(item.stack, source_path)
    return clip_traceback(redactor.redact(clean_text("".join(root.format()))))
