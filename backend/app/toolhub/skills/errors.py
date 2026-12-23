"""技能的调用没成时抛的异常（docs/design/store-v1.md 10.1、10.2、10.5），只在 toolhub 里用。

执行侧把它们换成错误码（execution/skill_base.py 的 stop_of）。说明交给模型和人看，不带对象键，也不带
沙箱里的代码起的文件名；原因进日志。
"""

from __future__ import annotations

__all__ = [
    "DeadlinePassedError",
    "SkillArgumentsError",
    "SkillError",
    "SnapshotInvalidError",
    "WorkspaceTooLargeError",
    "WorkspaceUnavailableError",
]


class SkillError(Exception):
    """下面几种的基类。"""


class SkillArgumentsError(SkillError):
    """参数、路径不合规，或者没有这个文件：交回模型改。"""


class DeadlinePassedError(SkillError):
    """运行的剩余时间用完了，含一直等不到同一个会话的上一次执行结束。"""


class WorkspaceUnavailableError(SkillError):
    """没有配 Redis 或对象存储、读写出错、工作区同时被别的执行改了。"""


class SnapshotInvalidError(SkillError):
    """快照不合规，整份不用。"""


class WorkspaceTooLargeError(SkillError):
    """超过工作区的上限：文件数、目录数、合计大小，或者压缩后的大小。"""
