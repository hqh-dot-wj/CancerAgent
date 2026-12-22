"""工具与操作的读取、复核时的加锁（docs/design/toolhub-v1.md 第 2.1、2.2、3.5、3.6 节，归 B3）。

tool_operation 有两组写：上游定义（current_*、position、warnings、*_seen_at）由同步和注册写
（repo/tools.py，B1）；复核和开关只改 approved_*、review_status、enabled、side_effect*，在服务层
改完行再经工作单元 flush。复核前用 lock_operation 锁住操作行再比 current_hash：同步在这之间改了
定义时，看到的就是新的哈希（tool_operation 没有 version 列，靠哈希防并发）。

OperationStore 是服务层用的端口：SQL 实现在这里，单测用 tests/helpers/toolhub_admin_memory.py
的内存实现，两者的行为由 tests/helpers/toolhub_admin_contract.py 钉住。
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.tables import InstalledToolTable, ToolOperationTable

__all__ = ["OperationStore", "SqlOperationStore"]

_T = InstalledToolTable
_O = ToolOperationTable


class OperationStore(Protocol):
    async def get_tool(self, tool_id: str) -> InstalledToolTable | None:
        """停用、吊销的照样返回。"""
        ...

    async def get_tools(self, tool_ids: Collection[str]) -> dict[str, InstalledToolTable]:
        """工具 ID → 工具；不存在的不出现。"""
        ...

    async def list_operations(self, tool_ids: Collection[str]) -> list[ToolOperationTable]:
        """这些工具的全部操作，含待复核、已移除、已停用的；按工具、服务返回的顺序排。"""
        ...

    async def lock_operation(self, tool_id: str, name: str) -> ToolOperationTable | None:
        """SELECT … FOR UPDATE 锁住一个操作；复核、改开关之前调。"""
        ...


class SqlOperationStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_tool(self, tool_id: str) -> InstalledToolTable | None:
        return await self._session.get(_T, tool_id)

    async def get_tools(self, tool_ids: Collection[str]) -> dict[str, InstalledToolTable]:
        ids = sorted(set(tool_ids))
        if not ids:
            return {}
        rows = (await self._session.execute(select(_T).where(_T.id.in_(ids)))).scalars()
        return {row.id: row for row in rows}

    async def list_operations(self, tool_ids: Collection[str]) -> list[ToolOperationTable]:
        ids = sorted(set(tool_ids))
        if not ids:
            return []
        stmt = select(_O).where(_O.tool_id.in_(ids)).order_by(_O.tool_id, _O.position, _O.name)
        return list((await self._session.execute(stmt)).scalars())

    async def lock_operation(self, tool_id: str, name: str) -> ToolOperationTable | None:
        stmt = (
            select(_O)
            .where(_O.tool_id == tool_id, _O.name == name)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()
