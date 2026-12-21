"""向量空间布局与分区 DDL（docs/design/knowledge-v1.md 第 2.5 节）。

kb_chunk_vector 按 space_id 做 LIST 分区，每个空间一个分区、一个 HNSW 表达式索引。
检索 SQL 里的向量表达式必须和索引表达式逐字一致，统一从 vector_expr / query_cast 取。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, cast

from pgvector.sqlalchemy import HALFVEC, VECTOR
from sqlalchemy import ColumnElement, Float, Text, bindparam, text
from sqlalchemy import cast as sql_cast
from sqlalchemy.ext.asyncio import AsyncSession

from app.model_hub.schemas import MAX_INDEXABLE_DIMS, EmbeddingSpaceOut

__all__ = [
    "PARENT_TABLE",
    "PARTITION_PREFIX",
    "SpaceLayout",
    "VectorType",
    "cosine_distance",
    "ensure_space_partition",
    "partition_name",
    "query_cast",
    "vector_expr",
]

type VectorType = Literal["vector", "halfvec"]

PARENT_TABLE = "kb_chunk_vector"
PARTITION_PREFIX = "kb_chunk_vector_s"
DISTANCE_OPERATOR = "<=>"  # 余弦距离，取值 0–2
# pg_advisory_xact_lock(类别, 空间 id) 的类别键，只用于建分区
_PARTITION_LOCK_CLASS = 0x4B42
_PARTITION_LOCK_TIMEOUT = "5s"
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)?$")


@dataclass(frozen=True, slots=True)
class SpaceLayout:
    space_id: int
    dims: int
    vector_type: VectorType

    def __post_init__(self) -> None:
        # 这三个值会拼进 DDL 和检索 SQL：只收正整数和两种类型名
        limit = MAX_INDEXABLE_DIMS.get(self.vector_type)
        if limit is None:
            raise ValueError(f"不支持的向量类型: {self.vector_type}")
        if not isinstance(self.space_id, int) or self.space_id < 1:
            raise ValueError(f"向量空间 id 不合法: {self.space_id}")
        if not isinstance(self.dims, int) or not 1 <= self.dims <= limit:
            raise ValueError(f"{self.vector_type} 的维度要在 1–{limit} 之间: {self.dims}")

    @classmethod
    def from_space(cls, space: EmbeddingSpaceOut) -> SpaceLayout:
        return cls(
            space_id=space.id,
            dims=space.dims,
            vector_type=cast(VectorType, space.vector_type),
        )

    @property
    def sql_type(self) -> str:
        return f"{self.vector_type}({self.dims})"

    @property
    def ops_class(self) -> str:
        return f"{self.vector_type}_cosine_ops"


def partition_name(space_id: int) -> str:
    if not isinstance(space_id, int) or space_id < 1:
        raise ValueError(f"向量空间 id 不合法: {space_id}")
    return f"{PARTITION_PREFIX}{space_id}"


def _identifier(name: str) -> str:
    if not _IDENTIFIER.match(name):
        raise ValueError(f"不合法的 SQL 标识符: {name}")
    return name


def vector_expr(layout: SpaceLayout, column: str = "embedding") -> str:
    """索引表达式里的向量列写法，如 embedding::vector(1024)；column 可以带表别名。"""
    return f"{_identifier(column)}::{layout.sql_type}"


def cosine_distance(
    layout: SpaceLayout,
    column: ColumnElement[Any],
    query: str | ColumnElement[Any],
) -> ColumnElement[float]:
    """SQLAlchemy Core 版的余弦距离，CAST(列 AS vector(D)) <=> CAST(:q AS vector(D))。

    和索引表达式一致，能走 HNSW；query 为字符串时是参数名，参数值用 vector_literal 生成。
    检索 SQL 用 Core 拼：f-string 拼出的 SELECT 会被 ruff S608 拦下。
    """
    sql_type: Any = (VECTOR if layout.vector_type == "vector" else HALFVEC)(layout.dims)
    target = bindparam(query, type_=Text) if isinstance(query, str) else query
    distance: ColumnElement[float] = sql_cast(column, sql_type).op("<=>", return_type=Float)(
        sql_cast(target, sql_type)
    )
    return distance


def query_cast(layout: SpaceLayout, param: str) -> str:
    """查询向量参数的写法，如 CAST(:q1 AS vector(1024))；参数值用 vector_literal 生成。"""
    return f"CAST(:{_identifier(param)} AS {layout.sql_type})"


async def _is_partition_ready(session: AsyncSession, name: str) -> bool:
    stmt = text(
        "SELECT to_regclass(:t) IS NOT NULL AND to_regclass(:hnsw) IS NOT NULL"
        " AND to_regclass(:kb_doc) IS NOT NULL"
    )
    params = {"t": name, "hnsw": f"{name}_hnsw", "kb_doc": f"{name}_kb_doc"}
    return bool((await session.execute(stmt, params)).scalar_one())


async def ensure_space_partition(session: AsyncSession, layout: SpaceLayout) -> None:
    """建这个空间的分区和索引，可以重复调用。已建好时只查一次目录，不执行 DDL。

    DDL 跟随调用方的事务提交：建分区会短暂锁住父表，调用方应尽快提交。
    lock_timeout 只在建分区这几条语句期间设为 5 秒，之后恢复原值，不影响调用方后面的语句。
    """
    name = partition_name(layout.space_id)
    if await _is_partition_ready(session, name):
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(CAST(:cls AS integer), CAST(:space_id AS integer))"),
        {"cls": _PARTITION_LOCK_CLASS, "space_id": layout.space_id},
    )
    previous = (await session.execute(text("SELECT current_setting('lock_timeout')"))).scalar_one()
    await session.execute(
        text("SELECT set_config('lock_timeout', :value, true)"),
        {"value": _PARTITION_LOCK_TIMEOUT},
    )
    await session.execute(
        text(
            f"CREATE TABLE IF NOT EXISTS {name} PARTITION OF {PARENT_TABLE}"
            f" FOR VALUES IN ({layout.space_id})"
        )
    )
    await session.execute(
        text(
            f"CREATE INDEX IF NOT EXISTS {name}_hnsw ON {name}"
            f" USING hnsw (({vector_expr(layout)}) {layout.ops_class})"
        )
    )
    await session.execute(
        text(f"CREATE INDEX IF NOT EXISTS {name}_kb_doc ON {name} (kb_id, document_id)")
    )
    await session.execute(
        text("SELECT set_config('lock_timeout', :value, true)"), {"value": previous}
    )
