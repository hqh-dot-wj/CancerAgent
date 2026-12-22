"""换向量模型接口的请求、响应模型（docs/design/knowledge-v1.md 第 11.5 节）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any

from pydantic import Field

from app.core.schemas import BaseSchema
from app.iam.schemas.names import TEXT_RULE
from app.knowledge.enums import MigrationStatus
from app.knowledge.spaces.progress import backfill_pace
from app.knowledge.tables import SpaceMigrationTable

__all__ = ["MigrationOut", "MigrationStartIn", "MigrationSwitchIn"]

SPACE_ID_MAX = 2**31 - 1  # 列是 integer
FORCE_REASON_MIN_LENGTH = 5
FORCE_REASON_MAX_LENGTH = 500
# 多行文本框里填写：允许换行，拒绝不可见字符；长度按规范化之后的字数算
ForceReason = Annotated[
    str, Field(min_length=FORCE_REASON_MIN_LENGTH, max_length=FORCE_REASON_MAX_LENGTH), TEXT_RULE
]


class MigrationStartIn(BaseSchema):
    """auto_switch：校验完整且评测达标后自动切换；没有评测集时不自动切。"""

    target_space_id: int = Field(ge=1, le=SPACE_ID_MAX)
    auto_switch: bool = False


class MigrationSwitchIn(BaseSchema):
    """评测不达标（eval_passed 为 false）时必须填写 force_reason。"""

    force_reason: ForceReason | None = None


class MigrationOut(BaseSchema):
    """进度是 done_chunks / total_chunks，只算在服务的分块：回填期间是估算，校验时重算。

    eval_report 里有新旧两个空间的评测报告；eval_passed 为空表示没有评测集、没有评测。
    rate_per_minute（块/分钟）、eta_seconds 只在回填中给；cost_cny 是这次回填的向量化花费（元），
    详情接口都给，列表只给未结束的那一条，写接口的响应不给（knowledge-admin-v2.md 第 3.7 节，
    算法见 spaces/progress.py）。
    """

    id: str
    kb_id: str
    from_space_id: int
    to_space_id: int
    status: MigrationStatus
    auto_switch: bool
    sweep_round: int
    total_chunks: int
    done_chunks: int
    eval_report: dict[str, Any] | None
    eval_passed: bool | None
    force_reason: str | None
    created_by: str
    switched_by: str | None
    switched_at: datetime | None
    retire_after: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_detail: str | None
    created_at: datetime
    updated_at: datetime
    backfill_started_at: datetime | None = None
    rate_per_minute: float | None = None
    eta_seconds: int | None = None
    cost_cny: float | None = None

    @classmethod
    def from_row(
        cls,
        row: SpaceMigrationTable,
        *,
        now: datetime | None = None,
        cost_cny: float | None = None,
    ) -> MigrationOut:
        """主键对外按字符串返回；游标、租约是 worker 的内部状态，不返回。now 为空时取当前时间。"""
        pace = backfill_pace(row, now or datetime.now(UTC))
        return cls(
            id=str(row.id),
            kb_id=str(row.kb_id),
            from_space_id=row.from_space_id,
            to_space_id=row.to_space_id,
            status=MigrationStatus(row.status),
            auto_switch=row.auto_switch,
            sweep_round=row.sweep_round,
            total_chunks=row.total_chunks,
            done_chunks=row.done_chunks,
            eval_report=row.eval_report,
            eval_passed=row.eval_passed,
            force_reason=row.force_reason,
            created_by=row.created_by,
            switched_by=row.switched_by,
            switched_at=row.switched_at,
            retire_after=row.retire_after,
            finished_at=row.finished_at,
            error_code=row.error_code,
            error_detail=row.error_detail,
            created_at=row.created_at,
            updated_at=row.updated_at,
            backfill_started_at=row.backfill_started_at,
            rate_per_minute=pace.rate_per_minute,
            eta_seconds=pace.eta_seconds,
            cost_cny=cost_cny,
        )
