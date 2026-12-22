"""运行时上报待优化问题（docs/design/agent-v1.md 第 15.1 节第 3 步）。

语义同 missed_service.upsert_missed_query：同库同规范化查询词（query_norm）处于 open 时累加
occurrences、更新最近一次的查询原文、命中数、最高分和时间，source 保持首次登记时的值；否则新建一条。
不同的是一次报多个知识库：一条 INSERT ... SELECT ... ON CONFLICT 批量写，不逐库执行。
只写 active 的库：报上来之前被删除（或正在删除）的库直接跳过，不会因为外键让整批失败。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import (
    DateTime,
    Float,
    Integer,
    Select,
    String,
    column,
    literal,
    select,
    text,
    values,
)
from sqlalchemy.dialects.postgresql import UUID, Insert, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.utils import utcnow, uuid7
from app.knowledge.enums import KnowledgeBaseStatus, MissedQuerySource, MissedQueryStatus
from app.knowledge.tables import KnowledgeBaseTable, MissedQueryTable
from app.knowledge.text import fold

__all__ = ["report_missed_query"]

# kb_missed_query.query_text、query_norm 的列宽，也是命中测试查询词的上限（schemas/retrieval.py）。
# 不 import 那边的常量：schemas.retrieval 依赖本包，会成环
QUERY_MAX_LENGTH = 500
_ACTIVE = KnowledgeBaseStatus.ACTIVE.value
# 和表上的列一一对应，顺序同 _rows() 里 select 的列
_INSERT_COLUMNS = (
    "id",
    "kb_id",
    "query_norm",
    "query_text",
    "source",
    "status",
    "hit_count",
    "top_score",
    "occurrences",
    "last_seen_at",
)


@dataclass(frozen=True, slots=True)
class _Report:
    text: str
    norm: str
    hit_count: int
    top_score: float | None


def _rows(kb_ids: Sequence[uuid.UUID], report: _Report) -> Select[*tuple[Any, ...]]:
    """每个知识库一行，id 在应用里按 UUIDv7 生成；JOIN knowledge_base 只留 active 的库。"""
    reported = values(
        column("id", UUID(as_uuid=True)), column("kb_id", UUID(as_uuid=True)), name="reported"
    ).data([(uuid7(), kb_id) for kb_id in kb_ids])
    kb = KnowledgeBaseTable
    return (
        select(
            reported.c.id,
            reported.c.kb_id,
            literal(report.norm, String),
            literal(report.text, String),
            literal(MissedQuerySource.RUNTIME.value, String),
            literal(MissedQueryStatus.OPEN.value, String),
            literal(report.hit_count, Integer),
            literal(report.top_score, Float),
            literal(1, Integer),
            literal(utcnow(), DateTime(timezone=True)),
        )
        .select_from(reported.join(kb, kb.id == reported.c.kb_id))
        .where(kb.status == _ACTIVE)
    )


def _upsert(kb_ids: Sequence[uuid.UUID], report: _Report) -> Insert:
    table = MissedQueryTable
    stmt = insert(table).from_select(list(_INSERT_COLUMNS), _rows(kb_ids, report))
    excluded = stmt.excluded
    return stmt.on_conflict_do_update(
        index_elements=["kb_id", "query_norm"],
        index_where=text("status = 'open'"),
        set_={
            "query_text": excluded.query_text,
            "hit_count": excluded.hit_count,
            "top_score": excluded.top_score,
            "occurrences": table.occurrences + 1,
            "last_seen_at": excluded.last_seen_at,
            "updated_at": excluded.last_seen_at,
        },
    )


async def report_missed_query(
    session: AsyncSession,
    *,
    kb_ids: Sequence[uuid.UUID],
    query: str,
    hit_count: int = 0,
    top_score: float | None = None,
) -> None:
    """source 记为 runtime，每个知识库各记一条（同一问题累加次数）；调用方负责提交。

    运行结束后由引擎在后台调用，不阻塞回复；调试运行不上报。
    查询词去掉首尾空白后为空时什么都不写；超长的截到和命中测试一样的上限。
    """
    cleaned = query.strip()[:QUERY_MAX_LENGTH]
    norm = fold(cleaned)[:QUERY_MAX_LENGTH]
    targets = list(dict.fromkeys(kb_ids))  # 同一个库报两次会让 ON CONFLICT 撞上同一行
    if not norm or not targets:
        return
    report = _Report(text=cleaned, norm=norm, hit_count=hit_count, top_score=top_score)
    await session.execute(_upsert(targets, report))
