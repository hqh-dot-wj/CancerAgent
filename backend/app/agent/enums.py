"""智能体的枚举（docs/design/agent-v1.md 第 0、11.1 节）。DSL、表和接口共用。"""

from __future__ import annotations

from enum import StrEnum


class AgentKind(StrEnum):
    """创建时选定，之后不能改。"""

    CHAT = "chat"
    TASK = "task"


class AgentStatus(StrEnum):
    ACTIVE = "active"
    DELETED = "deleted"
