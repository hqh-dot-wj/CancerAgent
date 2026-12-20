"""审计日志查询与导出：筛选条件、只读记录、读取端口及 SQL 实现、CSV 工具。

- 列表按 at 倒序、id 倒序键集翻页，多取 1 条判断 has_more，total 最多数到 TOTAL_COUNT_CAP。
- 导出不能用请求级会话：它在接口函数返回后就已提交关闭，CSV 却在那之后才开始流式输出。
  SqlAuditExportSource 自己从会话工厂开只读短会话，按同样的排序和键集分批读取。
- CSV 防公式注入：以 = + - @、制表符、回车开头的单元格前加单引号。
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol

from sqlalchemy import ColumnElement, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute

from app.core.audit import ActorType, AuditLogTable, AuditOutcome
from app.core.pagination import TOTAL_COUNT_CAP, CursorPayload, capped_count
from app.core.utils.json_util import dumps_str
from app.iam.ports import Page, PageRequest

EXPORT_MAX_ROWS = 50000
EXPORT_BATCH_SIZE = 1000
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"
CSV_BOM = "\ufeff"
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
LIKE_ESCAPE = "\\"

OUTCOME_LABELS: Mapping[str, str] = {
    AuditOutcome.SUCCESS: "成功",
    AuditOutcome.FAILURE: "失败",
    AuditOutcome.DENIED: "拒绝",
}
ACTOR_TYPE_LABELS: Mapping[str, str] = {
    ActorType.USER: "用户",
    ActorType.ANONYMOUS: "匿名",
    ActorType.SYSTEM: "系统",
}


@dataclass(frozen=True, slots=True)
class AuditLogFilter:
    """审计日志筛选条件，全部为空即不筛选。

    actor 匹配操作人姓名（不区分大小写的包含）或操作人 id（精确）；
    时间范围左闭右开：since <= at < until。
    """

    actor: str | None = None
    category: str | None = None
    action: str | None = None
    outcome: AuditOutcome | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None

    def to_summary(self) -> dict[str, str]:
        """有值的条件，写进导出审计的 summary；时间统一成 UTC ISO 8601。"""
        values = ((item.name, getattr(self, item.name)) for item in fields(self))
        return {name: _summary_text(value) for name, value in values if value is not None}


@dataclass(frozen=True, slots=True)
class AuditLogRecord:
    """一条审计日志的只读快照，字段与 audit_log 的列一一对应。"""

    id: str
    at: datetime
    actor_id: str | None
    actor_type: str
    actor_name: str | None
    action: str
    category: str
    outcome: str
    error_code: str | None
    resource_type: str | None
    resource_id: str | None
    resource_name: str | None
    summary: Mapping[str, Any]
    ip: str | None
    user_agent: str | None
    request_id: str | None
    trace_id: str | None


class AuditQueryStore(Protocol):
    async def list_audit_logs(
        self, filters: AuditLogFilter, page: PageRequest
    ) -> Page[AuditLogRecord]:
        """按 at 倒序、id 倒序键集翻页；total 最多数到 TOTAL_COUNT_CAP。"""
        ...

    async def list_audit_log_batch(
        self, filters: AuditLogFilter, *, after: CursorPayload | None, limit: int
    ) -> list[AuditLogRecord]:
        """导出用：排序与键集同上，只取一批，不计总数。"""
        ...


class AuditExportSource(Protocol):
    def stream_audit_logs(
        self, filters: AuditLogFilter, *, max_rows: int
    ) -> AsyncIterator[list[AuditLogRecord]]:
        """按 at 倒序、id 倒序分批产出，合计不超过 max_rows 条；开始迭代时才读库。"""
        ...


type BatchReader = Callable[[CursorPayload | None, int], Awaitable[list[AuditLogRecord]]]


# ---------------------------------------------------------------- 时间与游标


def format_utc(at: datetime) -> str:
    """UTC ISO 8601，以 Z 结尾，与接口 JSON 的时间格式一致；无时区的按 UTC 处理。"""
    aware = at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
    return aware.isoformat().replace("+00:00", "Z")


def _summary_text(value: object) -> str:
    return format_utc(value) if isinstance(value, datetime) else str(value)


def audit_cursor(record: AuditLogRecord) -> CursorPayload:
    """记录在排序中的位置，作为下一页或下一批的起点。"""
    return CursorPayload(sort_value=format_utc(record.at), id=record.id)


def parse_audit_cursor(payload: CursorPayload) -> tuple[datetime, uuid.UUID]:
    """还原游标里的 (at, id)；格式不对抛 ValueError。"""
    at = datetime.fromisoformat(payload.sort_value)
    aware = at.replace(tzinfo=UTC) if at.tzinfo is None else at
    return aware, uuid.UUID(payload.id)


def escape_like(value: str) -> str:
    """转义 LIKE 通配符，让用户输入的 % 和 _ 按字面匹配。"""
    return (
        value.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", f"{LIKE_ESCAPE}%")
        .replace("_", f"{LIKE_ESCAPE}_")
    )


# ---------------------------------------------------------------- SQL 查询

_COLUMNS = tuple(AuditLogTable.__table__.c[item.name] for item in fields(AuditLogRecord))
_ORDER = (AuditLogTable.at.desc(), AuditLogTable.id.desc())


def audit_filter_conditions(filters: AuditLogFilter) -> list[ColumnElement[bool]]:
    """把筛选条件翻译成 WHERE 子句（各条件之间为「且」）。"""
    outcome = filters.outcome.value if filters.outcome is not None else None
    exact: list[tuple[InstrumentedAttribute[Any], str | None]] = [
        (AuditLogTable.category, filters.category),
        (AuditLogTable.action, filters.action),
        (AuditLogTable.outcome, outcome),
        (AuditLogTable.resource_type, filters.resource_type),
        (AuditLogTable.resource_id, filters.resource_id),
    ]
    conditions = [column == value for column, value in exact if value is not None]
    if filters.actor:
        pattern = f"%{escape_like(filters.actor)}%"
        conditions.append(
            or_(
                AuditLogTable.actor_name.ilike(pattern, escape=LIKE_ESCAPE),
                AuditLogTable.actor_id == filters.actor,
            )
        )
    if filters.since is not None:
        conditions.append(AuditLogTable.at >= filters.since)
    if filters.until is not None:
        conditions.append(AuditLogTable.at < filters.until)
    return conditions


def _after_condition(after: CursorPayload) -> ColumnElement[bool]:
    # 不用 pagination.keyset_after：它把 id 按字符串绑定（::VARCHAR），PostgreSQL 无法与 uuid 列比较
    at, record_id = parse_audit_cursor(after)
    return tuple_(AuditLogTable.at, AuditLogTable.id) < tuple_(at, record_id)


def _to_record(values: dict[str, Any]) -> AuditLogRecord:
    return AuditLogRecord(
        **{**values, "id": str(values["id"]), "summary": dict(values["summary"] or {})}
    )


class SqlAuditQueryStore:
    """在给定会话上只读查询 audit_log，不提交也不写入。"""

    def __init__(self, session: AsyncSession, *, total_cap: int = TOTAL_COUNT_CAP) -> None:
        self._session = session
        self._total_cap = total_cap

    async def list_audit_logs(
        self, filters: AuditLogFilter, page: PageRequest
    ) -> Page[AuditLogRecord]:
        conditions = audit_filter_conditions(filters)
        counted = select(AuditLogTable.id).where(*conditions)
        total, capped = await capped_count(self._session, counted, self._total_cap)
        rows = await self._fetch_rows(conditions, page.after, page.limit + 1)
        return Page(
            items=rows[: page.limit],
            has_more=len(rows) > page.limit,
            total=total,
            total_capped=capped,
        )

    async def list_audit_log_batch(
        self, filters: AuditLogFilter, *, after: CursorPayload | None, limit: int
    ) -> list[AuditLogRecord]:
        return await self._fetch_rows(audit_filter_conditions(filters), after, limit)

    async def _fetch_rows(
        self, conditions: list[ColumnElement[bool]], after: CursorPayload | None, limit: int
    ) -> list[AuditLogRecord]:
        stmt = select(*_COLUMNS).where(*conditions)
        if after is not None:
            stmt = stmt.where(_after_condition(after))
        result = await self._session.execute(stmt.order_by(*_ORDER).limit(limit))
        return [_to_record(row._asdict()) for row in result.all()]


# ---------------------------------------------------------------- 分批导出


async def iter_audit_log_batches(
    read_batch: BatchReader, *, max_rows: int, batch_size: int
) -> AsyncIterator[list[AuditLogRecord]]:
    """按键集逐批读取，合计不超过 max_rows 条；某一批不满说明已经读完。"""
    if batch_size <= 0:
        raise ValueError("batch_size 必须为正数")
    after: CursorPayload | None = None
    remaining = max_rows
    while remaining > 0:
        limit = min(batch_size, remaining)
        batch = await read_batch(after, limit)
        if batch:
            yield batch
        if len(batch) < limit:
            return
        remaining -= len(batch)
        after = audit_cursor(batch[-1])


class SqlAuditExportSource:
    """导出数据源：每批从会话工厂开一个只读短会话，不依赖请求级会话。

    每批单独开会话而不是整个导出共用一个：客户端下载慢时，不会长时间占着连接和事务。
    audit_log 只追加、键集按 (at, id) 严格递减，跨批不会重复或遗漏已提交的记录。
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        batch_size: int = EXPORT_BATCH_SIZE,
    ) -> None:
        self._session_factory = session_factory
        self._batch_size = batch_size

    def stream_audit_logs(
        self, filters: AuditLogFilter, *, max_rows: int
    ) -> AsyncIterator[list[AuditLogRecord]]:
        reader = partial(self._read_batch, filters)
        return iter_audit_log_batches(reader, max_rows=max_rows, batch_size=self._batch_size)

    async def _read_batch(
        self, filters: AuditLogFilter, after: CursorPayload | None, limit: int
    ) -> list[AuditLogRecord]:
        async with self._session_factory() as session:
            # 连接级只读：psycopg 以 BEGIN READ ONLY 开启事务，归还连接池时自动复原
            await session.connection(execution_options={"postgresql_readonly": True})
            store = SqlAuditQueryStore(session)
            return await store.list_audit_log_batch(filters, after=after, limit=limit)


# ---------------------------------------------------------------- CSV

_CSV_COLUMNS: tuple[tuple[str, Callable[[AuditLogRecord], str | None]], ...] = (
    ("时间（UTC）", lambda r: format_utc(r.at)),
    ("操作人", lambda r: r.actor_name),
    ("操作人 ID", lambda r: r.actor_id),
    ("操作人类型", lambda r: ACTOR_TYPE_LABELS.get(r.actor_type, r.actor_type)),
    ("类别", lambda r: r.category),
    ("动作", lambda r: r.action),
    ("结果", lambda r: OUTCOME_LABELS.get(r.outcome, r.outcome)),
    ("错误码", lambda r: r.error_code),
    ("资源类型", lambda r: r.resource_type),
    ("资源 ID", lambda r: r.resource_id),
    ("资源名称", lambda r: r.resource_name),
    ("摘要", lambda r: dumps_str(r.summary) if r.summary else None),
    ("IP", lambda r: r.ip),
    ("客户端", lambda r: r.user_agent),
    ("请求 ID", lambda r: r.request_id),
    ("链路 ID", lambda r: r.trace_id),
    ("记录 ID", lambda r: r.id),
)
CSV_HEADER: tuple[str, ...] = tuple(title for title, _ in _CSV_COLUMNS)


def csv_safe_cell(value: str | None) -> str:
    """以公式触发字符开头的单元格前加单引号，Excel 按文本显示而不执行（防 CSV 公式注入）。"""
    if value is None:
        return ""
    return f"'{value}" if value.startswith(CSV_FORMULA_PREFIXES) else value


def audit_csv_row(record: AuditLogRecord) -> list[str]:
    return [csv_safe_cell(read(record)) for _, read in _CSV_COLUMNS]


def render_csv(rows: Iterable[Sequence[str]]) -> str:
    buffer = io.StringIO()
    # 默认 excel 方言：逗号分隔、CRLF 换行，含逗号、引号、换行的单元格自动加引号
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue()


async def iter_audit_csv(
    batches: AsyncIterator[Sequence[AuditLogRecord]],
) -> AsyncIterator[bytes]:
    """UTF-8 带 BOM 的 CSV 字节流（Excel 直接打开不乱码）：先表头，之后每批一块。"""
    yield (CSV_BOM + render_csv([CSV_HEADER])).encode("utf-8")
    async for batch in batches:
        yield render_csv(audit_csv_row(record) for record in batch).encode("utf-8")
