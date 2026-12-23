"""函数工具的草稿、版本和它唯一的操作行的读写（docs/design/executor-v1.md 10.1、10.2，归 P2）。

- 改草稿、发布、回滚、改配置之前先用 lock_tool 锁住工具行（SELECT … FOR UPDATE），同一个工具的
  这几种写互斥：发布读到的草稿就是 If-Match 校验过的那份，版本号 max + 1 不会撞上；
- 新建时工具和草稿一起写，在保存点里 flush：工具名撞上唯一约束转成 409 TOOL_NAME_DUPLICATE，
  请求事务还能接着用；
- 版本列表按 number 倒序键集翻页，不读代码和 analysis（defer），每页最多 100 个版本也不会把
  几十 MB 的代码读进内存。

FunctionStore 是服务层用的端口：SQL 实现在这里，单测用 tests/helpers/toolhub_admin_memory.py 的
内存实现，两者的行为由 tests/helpers/toolhub_function_contract.py 钉住。
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.toolhub.errors import tool_name_duplicate
from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.repo.bindings import translate_unique_violation
from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = ["TOOL_NAME_CONSTRAINT", "FunctionStore", "SqlFunctionStore"]

TOOL_NAME_CONSTRAINT = "uq_installed_tool_name"

_T = InstalledToolTable
_D = ToolFunctionDraftTable
_V = ToolFunctionVersionTable


class FunctionStore(Protocol):
    async def lock_tool(self, tool_id: str) -> InstalledToolTable | None:
        """SELECT … FOR UPDATE 锁住工具行；改草稿、发布、回滚、改配置之前调。"""
        ...

    async def is_name_taken(self, name: str) -> bool:
        """先查一次给出 409；并发的重名由唯一约束兜底（add_tool）。"""
        ...

    async def add_tool(self, tool: InstalledToolTable, draft: ToolFunctionDraftTable) -> None:
        """工具和草稿一起写；工具名重复时 409 TOOL_NAME_DUPLICATE。"""
        ...

    async def get_draft(self, tool_id: str) -> ToolFunctionDraftTable | None: ...

    async def lock_draft(self, tool_id: str) -> ToolFunctionDraftTable | None:
        """读到的是库里最新的一份；调用方已经锁住了工具行。"""
        ...

    async def get_version(self, tool_id: str, version_id: str) -> ToolFunctionVersionTable | None:
        """不属于这个工具的版本和不存在一样，返回 None。"""
        ...

    async def get_versions(
        self, version_ids: Collection[str]
    ) -> dict[str, ToolFunctionVersionTable]:
        """版本 ID → 版本；不存在的不出现。绑定列表一次取齐各工具的当前版本。"""
        ...

    async def list_versions(
        self, tool_id: str, *, before_number: int | None, limit: int
    ) -> list[ToolFunctionVersionTable]:
        """number 倒序，只取 number < before_number 的，最多 limit 个；不读代码和 analysis。"""
        ...

    async def count_versions(self, tool_id: str) -> int: ...

    async def last_version_number(self, tool_id: str) -> int:
        """最大的版本号；还没发布过时是 0。"""
        ...

    async def add_version(self, row: ToolFunctionVersionTable) -> None: ...

    async def add_operation(self, row: ToolOperationTable) -> None:
        """第一次发布时写操作行；之后发布、回滚改这一行（OperationStore.lock_operation）。"""
        ...


class SqlFunctionStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_tool(self, tool_id: str) -> InstalledToolTable | None:
        stmt = (
            select(_T)
            .where(_T.id == tool_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def is_name_taken(self, name: str) -> bool:
        stmt = select(_T.id).where(_T.name == name).limit(1)
        return (await self._session.execute(stmt)).first() is not None

    async def add_tool(self, tool: InstalledToolTable, draft: ToolFunctionDraftTable) -> None:
        try:
            async with self._session.begin_nested():
                self._session.add(tool)
                await self._session.flush()
                self._session.add(draft)
                await self._session.flush()
        except IntegrityError as exc:
            error = translate_unique_violation(exc, {TOOL_NAME_CONSTRAINT: tool_name_duplicate})
            if error is None:
                raise
            raise error from exc

    async def get_draft(self, tool_id: str) -> ToolFunctionDraftTable | None:
        return await self._session.get(_D, tool_id)

    async def lock_draft(self, tool_id: str) -> ToolFunctionDraftTable | None:
        stmt = (
            select(_D)
            .where(_D.tool_id == tool_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_version(self, tool_id: str, version_id: str) -> ToolFunctionVersionTable | None:
        stmt = select(_V).where(_V.tool_id == tool_id, _V.id == version_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_versions(
        self, version_ids: Collection[str]
    ) -> dict[str, ToolFunctionVersionTable]:
        ids = sorted(set(version_ids))
        if not ids:
            return {}
        rows = (await self._session.execute(select(_V).where(_V.id.in_(ids)))).scalars()
        return {row.id: row for row in rows}

    async def list_versions(
        self, tool_id: str, *, before_number: int | None, limit: int
    ) -> list[ToolFunctionVersionTable]:
        stmt = select(_V).options(defer(_V.source), defer(_V.analysis)).where(_V.tool_id == tool_id)
        if before_number is not None:
            stmt = stmt.where(_V.number < before_number)
        stmt = stmt.order_by(_V.number.desc()).limit(limit)
        return list((await self._session.execute(stmt)).scalars().all())

    async def count_versions(self, tool_id: str) -> int:
        stmt = select(func.count()).select_from(_V).where(_V.tool_id == tool_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def last_version_number(self, tool_id: str) -> int:
        stmt = select(func.max(_V.number)).where(_V.tool_id == tool_id)
        return int((await self._session.execute(stmt)).scalar_one_or_none() or 0)

    async def add_version(self, row: ToolFunctionVersionTable) -> None:
        self._session.add(row)
        await self._session.flush()

    async def add_operation(self, row: ToolOperationTable) -> None:
        self._session.add(row)
        await self._session.flush()
