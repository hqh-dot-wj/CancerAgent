"""新建的工具授给全员「使用」（docs/design/toolhub-v1.md 3.3）。

写法同 resources.grant_everyone_use，不同的是经请求的 IAM 存储写（SQL 实现还是同一个会话、同一个
事务），单测换成内存实现也能用。
"""

from __future__ import annotations

from typing import Any

from app.core.utils import utcnow
from app.iam.permissions import EVERYONE, ResourceType
from app.iam.ports import GrantRecord
from app.toolhub.admin.context import AdminContext
from app.toolhub.resources import DEFAULT_GRANT_LEVEL

__all__ = ["grant_default_use"]


async def grant_default_use(ctx: AdminContext, tool_id: str) -> dict[str, Any]:
    """返回写进审计摘要的 default_grant（agent-v1.md 18.3）。"""
    await ctx.iam.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.TOOL,
            resource_id=tool_id,
            subject=EVERYONE,
            level=DEFAULT_GRANT_LEVEL,
            granted_by=ctx.principal.user_id,
            granted_at=utcnow(),
        )
    )
    return {
        "subject_type": EVERYONE.type.value,
        "subject_id": EVERYONE.id,
        "level": int(DEFAULT_GRANT_LEVEL),
    }
