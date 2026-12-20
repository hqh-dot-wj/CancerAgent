"""审计日志的响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.core.audit import ActorType, AuditOutcome
from app.core.schemas import BaseSchema


class AuditLogOut(BaseSchema):
    """一条审计日志。actor_name、resource_name 是写入时的快照，之后改名或删除不影响。"""

    id: str
    at: datetime
    actor_id: str | None
    actor_type: ActorType
    actor_name: str | None
    action: str
    category: str
    outcome: AuditOutcome
    error_code: str | None
    resource_type: str | None
    resource_id: str | None
    resource_name: str | None
    summary: dict[str, Any]
    ip: str | None
    user_agent: str | None
    request_id: str | None
    trace_id: str | None
