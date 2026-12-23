"""目录页的查询：包列表，和最近被吊销的已安装版本（docs/design/store-v1.md 6.5、7.7）。

列表按 (updated_at, id) 倒序键集翻页，写法同 repo/tools.py：名称、包 ID 包含匹配不分大小写，LIKE 的
通配符按字面匹配。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.pagination import (
    CursorPayload,
    capped_count,
    decode_cursor,
    encode_cursor,
    keyset_after,
)
from app.toolhub.enums import PackageVersionStatus, RiskLevel, StoreVersionStatus, ToolType
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.store_tables import StorePackageTable, StorePackageVersionTable
from app.toolhub.tables import InstalledToolTable

__all__ = [
    "CatalogFilters",
    "CatalogPage",
    "CatalogRow",
    "RevokedInstall",
    "list_catalog",
    "list_revoked_installs",
]

LIKE_ESCAPE = "\\"
_P = StorePackageTable
_V = StorePackageVersionTable
_I = ToolPackageVersionTable
_T = InstalledToolTable


@dataclass(frozen=True, slots=True)
class CatalogFilters:
    """risk 是最新正式版的。"""

    q: str | None = None
    package_type: ToolType | None = None
    risk: RiskLevel | None = None


@dataclass(frozen=True, slots=True)
class CatalogRow:
    package: StorePackageTable
    latest: StorePackageVersionTable  # 最新的正式版


@dataclass(frozen=True, slots=True)
class CatalogPage:
    rows: list[CatalogRow]
    next_cursor: str | None
    has_more: bool
    total: int
    total_capped: bool


@dataclass(frozen=True, slots=True)
class RevokedInstall:
    tool: InstalledToolTable
    revoked: StorePackageVersionTable


def _contains_pattern(query: str) -> str:
    escaped = query.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
    escaped = escaped.replace("%", f"{LIKE_ESCAPE}%").replace("_", f"{LIKE_ESCAPE}_")
    return f"%{escaped}%"


def _conditions(filters: CatalogFilters) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    query = unicodedata.normalize("NFC", filters.q or "").strip()
    if query:
        pattern = _contains_pattern(query)
        conditions.append(
            or_(
                _P.display_name.ilike(pattern, escape=LIKE_ESCAPE),
                _P.id.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    if filters.package_type is not None:
        conditions.append(_P.type == filters.package_type.value)
    if filters.risk is not None:
        conditions.append(_V.risk == filters.risk.value)
    return conditions


def _parse_cursor(cursor: str) -> tuple[datetime, str]:
    payload = decode_cursor(cursor)
    try:
        at = datetime.fromisoformat(payload.sort_value)
    except ValueError as exc:
        raise AppError(
            status_code=HTTPStatus.BAD_REQUEST,
            code="INVALID_CURSOR",
            title="分页游标无效",
            detail="无法解析请求传入的分页 cursor 参数",
        ) from exc
    return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)), payload.id


async def list_catalog(
    session: AsyncSession, filters: CatalogFilters, *, cursor: str | None, limit: int
) -> CatalogPage:
    """只有预发布版的包 latest_version 为空，连接不上，自然不在列表里。"""
    latest = and_(_V.package_id == _P.id, _V.version == _P.latest_version)
    conditions = _conditions(filters)
    counted = select(_P.id).join(_V, latest).where(*conditions)
    total, capped = await capped_count(session, counted)
    stmt = select(_P, _V).join(_V, latest).where(*conditions)
    if cursor is not None:
        at, after_id = _parse_cursor(cursor)
        stmt = stmt.where(keyset_after(_P.updated_at.expression, _P.id.expression, at, after_id))
    stmt = stmt.order_by(_P.updated_at.desc(), _P.id.desc()).limit(limit + 1)
    rows = (await session.execute(stmt)).all()
    found = [CatalogRow(package, version) for package, version in rows]
    page = found[:limit]
    has_more = len(found) > limit
    next_cursor = None
    if has_more:
        last = page[-1].package
        next_cursor = encode_cursor(
            CursorPayload(sort_value=last.updated_at.isoformat(), id=last.id)
        )
    return CatalogPage(page, next_cursor, has_more, total, capped)


async def list_revoked_installs(
    session: AsyncSession, *, since: datetime, limit: int
) -> list[RevokedInstall]:
    """装着的版本里被吊销的，最近吊销的在前；卸载了的不算。"""
    stmt = (
        select(_T, _V)
        .join(_I, _I.tool_id == _T.id)
        .join(_V, and_(_V.package_id == _I.package_id, _V.version == _I.version))
        .where(
            _I.status == PackageVersionStatus.REVOKED.value,
            _V.status == StoreVersionStatus.REVOKED.value,
            _V.revoked_at >= since,
        )
        .order_by(_V.revoked_at.desc(), _I.id)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [RevokedInstall(tool, revoked) for tool, revoked in rows]
