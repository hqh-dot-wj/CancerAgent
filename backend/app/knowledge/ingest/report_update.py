"""按键合并解析报告（knowledge-admin-v2.md 第 4 节）。

parse_report 由解析、OCR 阶段整体写入；之后的阶段（分块阶段的手改继承、清洗统计）只往里并自己
那几个键，用 merge_parse_report。合并在一条 UPDATE 里由数据库完成：读和写之间不留空档，
两个写入方各并各的键，不会互相覆盖。

告警（warnings）按告警码替换：先去掉码名相同的旧告警（「码」或「码:参数」），再追加新的，
其余告警原样保留、顺序不变。重新分块不重新解析时，上次写的同类告警就这样被换掉。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["WARNINGS_KEY", "merge_parse_report"]

WARNINGS_KEY = "warnings"

# 原值不是对象时当空对象；patch 里的键整体覆盖同名键
_MERGE_SQL = """
UPDATE kb_document
SET parse_report = (
  CASE WHEN jsonb_typeof(parse_report) = 'object' THEN parse_report ELSE '{}' END
) || CAST(:patch AS jsonb)
WHERE id = :document_id
RETURNING id
"""

# 同上，再把 warnings 换成：码名不在 :codes 里的旧告警（按原顺序）接上 :added
_MERGE_WITH_WARNINGS_SQL = """
UPDATE kb_document
SET parse_report = (
  CASE WHEN jsonb_typeof(parse_report) = 'object' THEN parse_report ELSE '{}' END
) || CAST(:patch AS jsonb) || jsonb_build_object('warnings', (
  SELECT coalesce(jsonb_agg(w.value ORDER BY w.ordinality), CAST('[]' AS jsonb))
  FROM jsonb_array_elements(
    CASE WHEN jsonb_typeof(parse_report -> 'warnings') = 'array'
      THEN parse_report -> 'warnings' ELSE CAST('[]' AS jsonb) END
  ) WITH ORDINALITY AS w(value, ordinality)
  WHERE NOT (split_part(w.value #>> '{}', ':', 1) = ANY(CAST(:codes AS text[])))
) || CAST(:added AS jsonb))
WHERE id = :document_id
RETURNING id
"""


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


async def merge_parse_report(
    session: AsyncSession,
    document_id: uuid.UUID,
    patch: Mapping[str, Any],
    *,
    warnings: Mapping[str, str | None] | None = None,
) -> bool:
    """把 patch 的键并进文档的 parse_report，返回文档是否存在。只执行语句，事务由调用方提交。

    - patch：顶层键 → 值，值要能序列化成 JSON；同名键整体覆盖，其余键不动。不能含 warnings。
    - warnings：告警码 → 新告警。值为 None 表示只去掉这一码的旧告警，如
      ``{"manual_overridden": "manual_overridden:3"}``、``{"noise_high": None}``。
    """
    if WARNINGS_KEY in patch:
        raise ValueError("告警用 warnings 参数按码替换，不要放进 patch")
    params: dict[str, Any] = {"document_id": document_id, "patch": _dumps(dict(patch))}
    sql = _MERGE_SQL
    if warnings:
        sql = _MERGE_WITH_WARNINGS_SQL
        params["codes"] = list(warnings)
        params["added"] = _dumps([value for value in warnings.values() if value])
    return (await session.execute(text(sql), params)).first() is not None
