"""知识库读数（knowledge-admin-v2.md 第 3.1、3.2 节）：本库花费、文档标签统计。只读。

本库花费转调模型中心的用量子门面（ModelHubPort.usage）：按 kb_id（可加 document_id）筛选，
合计一次、按用途分组一次。子门面本身不判权限，接口挂的是知识库的 view 守卫，不要求 model.read。
0008 之前的流水没有 kb_id，统计从上线之后开始。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import utcnow
from app.iam.resource_deps import AuthorizedResource
from app.knowledge.bases_service import kb_id_of
from app.knowledge.errors import document_not_found
from app.knowledge.ports import ModelHubPort
from app.knowledge.schemas.documents_admin import TAG_COUNTS_MAX, TagCountOut
from app.knowledge.schemas.stats import KbUsageOut, KbUsagePurposeOut
from app.model_hub.domain import UsagePurpose
from app.model_hub.domain.usage import UsageGroupBy, UsageQuery

__all__ = ["get_kb_usage", "list_document_tags"]

# 每个用途一行，再加一行「未标注」：分组不会被截断进 others
PURPOSE_GROUPS_LIMIT = len(UsagePurpose) + 1
_GROUP_ONLY_FIELDS = {"key", "label"}

_TAG_COUNTS_SQL = """
SELECT tag, count(*) AS documents
FROM kb_document AS d, unnest(d.tags) AS tag
WHERE d.kb_id = :kb_id AND d.status <> 'deleting'
GROUP BY tag
ORDER BY documents DESC, tag
LIMIT :limit
"""


def _document_key(raw: str | None) -> str | None:
    """流水里记的是规范的 UUID 字符串；不是合法 UUID 的按文档不存在处理。"""
    if raw is None:
        return None
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        raise document_not_found() from None


async def get_kb_usage(
    model_hub: ModelHubPort,
    resource: AuthorizedResource,
    *,
    days: int,
    document_id: str | None,
) -> KbUsageOut:
    """最近 days 天的合计与按用途的分组；document_id 只看这份文档的调用（同时仍限定本库）。"""
    until = utcnow()
    since = until - timedelta(days=days)
    query = UsageQuery(
        since=since,
        until=until,
        kb_id=str(kb_id_of(resource)),
        document_id=_document_key(document_id),
    )
    summary = await model_hub.usage.summary(query)
    groups = await model_hub.usage.groups(
        query, group_by=UsageGroupBy.PURPOSE, limit=PURPOSE_GROUPS_LIMIT
    )
    by_purpose = [
        KbUsagePurposeOut(**row.model_dump(exclude=_GROUP_ONLY_FIELDS), purpose=row.key)
        for row in groups.items
    ]
    totals = summary.model_dump(exclude={"since", "until"})
    return KbUsageOut(**totals, since=since, until=until, by_purpose=by_purpose)


async def list_document_tags(
    session: AsyncSession, resource: AuthorizedResource
) -> list[TagCountOut]:
    """未删除文档的标签和文档数，按数量倒序（同数按标签），最多 TAG_COUNTS_MAX 个。"""
    params = {"kb_id": kb_id_of(resource), "limit": TAG_COUNTS_MAX}
    result = await session.execute(text(_TAG_COUNTS_SQL), params)
    return [TagCountOut(tag=tag, count=int(documents)) for tag, documents in result.all()]
