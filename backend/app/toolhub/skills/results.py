"""技能脚本的结果：交给模型的文本和执行详情（docs/design/store-v1.md 10.2、10.4）。纯函数。

脚本跑完的拼成一段文本，没有内容的段落不写：

    退出码：0
    标准输出：
    …
    标准错误：
    …
    工作区的变化：
    新增 outputs/weekly.docx（12.3 KB）

- 先脱敏，再截断。stdout 留前 16 KiB，stderr 留最后 4 KiB：脚本出错时，异常的类型和说明在 traceback
  的末尾。截断写在段落的标题里；
- executor 只给前 64 KiB，截断之前只遮了这次调用的密钥，这里遮的是智能体绑的所有技能的：它截过的，
  别的技能的密钥可能正好断在末尾，认不出来，所以末尾留出最长的一种写法那么长，不交出去；
- 变化最多列 50 项，其余写「另有 N 项」；文件名是脚本起的，也脱敏；
- 执行详情（ToolCallResult.data）里的几样同交给模型的，变化也只有前 50 项，截没截都另有一个标志；
- 执行失败的多半没有退出码：executor 那时给 0，和真的退出码 0 分不开，当作没有。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_STATUS_SUCCEEDED,
    ExecuteResponse,
    StreamPreview,
    WorkspaceChange,
)
from app.toolhub.executor.redact import Redactor

__all__ = [
    "CHANGES_SHOWN_MAX",
    "STDERR_MAX_BYTES",
    "STDOUT_MAX_BYTES",
    "ScriptReport",
    "clip_bytes",
    "clip_text",
    "script_report",
    "shown_size",
]

_KIB = 1024
_MIB = 1024 * _KIB
STDOUT_MAX_BYTES = 16 * _KIB
STDERR_MAX_BYTES = 4 * _KIB
CHANGES_SHOWN_MAX = 50
_KIND_NAMES = MappingProxyType({"added": "新增", "modified": "修改", "deleted": "删除"})


def shown_size(size: int) -> str:
    if size < _KIB:
        return f"{size} B"
    return f"{size / _KIB:.1f} KB" if size < _MIB else f"{size / _MIB:.1f} MB"


def clip_text(text: str, max_chars: int) -> tuple[str, bool]:
    """（前 max_chars 个字符，截没截）。"""
    return text[:max_chars], len(text) > max_chars


def clip_bytes(text: str, limit: int) -> tuple[str, bool]:
    """（UTF-8 的前 limit 个字节，截没截）；截在一个字中间时，丢掉那半个。"""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    return data[:limit].decode("utf-8", errors="ignore"), True


def _clip_tail(text: str, limit: int) -> tuple[str, bool]:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    return data[-limit:].decode("utf-8", errors="ignore"), True


@dataclass(frozen=True, slots=True)
class _Stream:
    """stdout 或 stderr 交出去的部分；kept 说明留的是哪一段，没截断时为空。"""

    text: str
    kept: str = ""

    def section(self, title: str) -> list[str]:
        """只有空白的不写。"""
        if not self.text.strip():
            return []
        heading = f"{title}（{self.kept}）：" if self.kept else f"{title}："
        return [heading, self.text.rstrip("\r\n")]


def _redacted(preview: StreamPreview, redactor: Redactor) -> str:
    return redactor.head(preview.text) if preview.truncated else redactor.text(preview.text)


def _stdout(preview: StreamPreview, redactor: Redactor) -> _Stream:
    text, cut = clip_bytes(_redacted(preview, redactor), STDOUT_MAX_BYTES)
    kept = f"只留前 {STDOUT_MAX_BYTES // _KIB} KiB" if cut or preview.truncated else ""
    return _Stream(text, kept)


def _stderr(preview: StreamPreview, redactor: Redactor) -> _Stream:
    """executor 只给前 64 KiB：它截过的，这里的末尾不是真正的末尾。"""
    text, cut = _clip_tail(_redacted(preview, redactor), STDERR_MAX_BYTES)
    limit = f"{STDERR_MAX_BYTES // _KIB} KiB"
    if preview.truncated:
        return _Stream(text, f"太长，只留其中 {limit}")
    return _Stream(text, f"只留最后 {limit}" if cut else "")


@dataclass(frozen=True, slots=True)
class _Change:
    path: str
    size: int
    kind: str

    def line(self) -> str:
        name = f"{_KIND_NAMES[self.kind]} {self.path}"
        return name if self.kind == "deleted" else f"{name}（{shown_size(self.size)}）"

    def detail(self) -> dict[str, Any]:
        return {"path": self.path, "size": self.size, "kind": self.kind}


def _change_lines(changes: Sequence[_Change]) -> list[str]:
    if not changes:
        return []
    lines = [change.line() for change in changes[:CHANGES_SHOWN_MAX]]
    if len(changes) > CHANGES_SHOWN_MAX:
        lines.append(f"另有 {len(changes) - CHANGES_SHOWN_MAX} 项")
    return ["工作区的变化：", *lines]


def _changes(items: Sequence[WorkspaceChange], redactor: Redactor) -> tuple[_Change, ...]:
    return tuple(
        _Change(redactor.text(item.path), item.size, item.kind)
        for item in items
        if item.kind in _KIND_NAMES
    )


@dataclass(frozen=True, slots=True)
class ScriptReport:
    """executor 交回来的退出码、输出和变化，都脱敏、截断过。"""

    exit_code: int | None
    stdout: _Stream
    stderr: _Stream
    changes: tuple[_Change, ...]

    @property
    def text(self) -> str:
        lines = [] if self.exit_code is None else [f"退出码：{self.exit_code}"]
        lines += self.stdout.section("标准输出")
        lines += self.stderr.section("标准错误")
        lines += _change_lines(self.changes)
        return "\n".join(lines)

    def data(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "stdout": self.stdout.text,
            "stderr": self.stderr.text,
            "stdout_truncated": bool(self.stdout.kept),
            "stderr_truncated": bool(self.stderr.kept),
            "changes": [change.detail() for change in self.changes[:CHANGES_SHOWN_MAX]],
            "changes_truncated": len(self.changes) > CHANGES_SHOWN_MAX,
        }


def script_report(reply: ExecuteResponse, redactor: Redactor) -> ScriptReport:
    exited = reply.status == EXECUTION_STATUS_SUCCEEDED or reply.exit_code != 0
    return ScriptReport(
        exit_code=reply.exit_code if exited else None,
        stdout=_stdout(reply.stdout, redactor),
        stderr=_stderr(reply.stderr, redactor),
        changes=_changes(reply.changes, redactor),
    )
