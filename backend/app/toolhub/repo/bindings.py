"""绑定、绑定的操作、HTTP 凭据的读写（docs/design/toolhub-v1.md 第 2.3、2.4、7 节，归 B3）。

- 新建、修改绑定按固定的顺序加锁：
  1. hold_tool、hold_tool_of：工具行（FOR SHARE）。升级、切换、改工具、同步、吊销、卸载改工具之前
     都锁这一行（FOR UPDATE），两边总有先后，锁住以后按工具当前的清单、操作、状态校验；
  2. lock_agent_bindings：这个智能体的事务级咨询锁。数量上限、别名和函数名的唯一检查都在锁里做，
     并发新建不会超过 20 个，也不会撞上函数名的唯一约束；
  3. lock_binding：绑定行。
  工具行要在绑定行之前：升级、改工具也是锁住工具行再动绑定行（repo/packages.py），反过来会互相等
  死。也在咨询锁之前：等升级的时候，不拖住同一个智能体的别的绑定。删除不看工具的内容，只锁绑定行；
- 别名、凭据名重复时唯一约束兜底：写在保存点里，冲突转成 409，请求事务还能接着用；
- 删绑定时它的操作随外键级联删除（ON DELETE CASCADE）。

BindingStore、CredentialStore 是服务层用的端口，内存实现在 tests/helpers/toolhub_admin_memory.py。
clear_binding_credentials 给工具侧（B1）用：工具改成 shared，或 per_binding 的工具换了认证方式、
请求头名时，清掉各绑定自带的凭据；函数工具的绑定连同配置（config_override）和密钥提示一起清。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Protocol

from sqlalchemy import delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.toolhub.errors import binding_alias_duplicate, http_credential_name_duplicate
from app.toolhub.tables import (
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
)

__all__ = [
    "BindingStore",
    "CredentialStore",
    "SqlBindingStore",
    "SqlCredentialStore",
    "clear_binding_credentials",
    "translate_unique_violation",
]

_UNIQUE_VIOLATION = "23505"
ALIAS_CONSTRAINT = "uq_tool_binding_agent_alias"
CREDENTIAL_NAME_CONSTRAINT = "uq_http_credential_agent_name"
_LOCK_PREFIX = "toolhub.bindings"

_T = InstalledToolTable
_B = ToolBindingTable
_BO = ToolBindingOperationTable
_C = HttpCredentialTable


def translate_unique_violation(
    exc: IntegrityError, errors: Mapping[str, Callable[[], AppError]]
) -> AppError | None:
    """唯一约束冲突按约束名转成接口错误；别的约束、没登记的约束返回 None，由调用方原样抛出。"""
    orig = exc.orig
    if getattr(orig, "sqlstate", None) != _UNIQUE_VIOLATION:
        return None
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if not isinstance(name, str):
        message = str(orig)
        name = next((key for key in errors if key in message), None)
    factory = errors.get(name) if name is not None else None
    return factory() if factory is not None else None


class BindingStore(Protocol):
    async def hold_tool(self, tool_id: str) -> InstalledToolTable | None:
        """SELECT … FOR SHARE，返回最新的行：到事务结束之前没人能改它、删它，绑定之间互不妨碍。"""
        ...

    async def hold_tool_of(self, agent_id: uuid.UUID, binding_id: str) -> InstalledToolTable | None:
        """同 hold_tool，锁的是绑定的那个工具；绑定不属于这个智能体时返回 None。"""
        ...

    async def lock_agent_bindings(self, agent_id: uuid.UUID) -> None:
        """事务级咨询锁：同一个智能体的绑定写操作排队，提交或回滚时释放。"""
        ...

    async def list_bindings(self, agent_id: uuid.UUID) -> list[ToolBindingTable]:
        """按创建时间排。"""
        ...

    async def lock_binding(self, agent_id: uuid.UUID, binding_id: str) -> ToolBindingTable | None:
        """不属于这个智能体的和不存在一样，返回 None。"""
        ...

    async def count_bindings(self, agent_id: uuid.UUID) -> int: ...

    async def list_aliases(self, agent_id: uuid.UUID) -> set[str]: ...

    async def list_function_names(self, agent_id: uuid.UUID) -> set[str]: ...

    async def list_binding_operations(
        self, binding_ids: Collection[str]
    ) -> list[ToolBindingOperationTable]: ...

    async def list_binding_ids_with_operation(self, tool_id: str, operation: str) -> list[str]:
        """启用了这个操作的绑定（停用操作时数受影响的智能体）。"""
        ...

    async def add_binding(
        self, row: ToolBindingTable, operations: Sequence[ToolBindingOperationTable]
    ) -> None:
        """别名在这个智能体里重复时 409 BINDING_ALIAS_DUPLICATE。"""
        ...

    async def add_operations(self, rows: Sequence[ToolBindingOperationTable]) -> None: ...

    async def remove_operations(self, binding_id: str, operations: Collection[str]) -> None:
        """立即删除：同一个事务里接着加的操作可以用回这些函数名。"""
        ...

    async def delete_binding(self, row: ToolBindingTable) -> None:
        """绑定的操作随外键级联删除。"""
        ...


class CredentialStore(Protocol):
    async def list_credentials(self, agent_id: uuid.UUID) -> list[HttpCredentialTable]:
        """按名称排。"""
        ...

    async def lock_credential(
        self, agent_id: uuid.UUID, credential_id: str
    ) -> HttpCredentialTable | None:
        """不属于这个智能体的和不存在一样，返回 None。"""
        ...

    async def add_credential(self, row: HttpCredentialTable) -> None:
        """名称在这个智能体里重复时 409 HTTP_CREDENTIAL_NAME_DUPLICATE。"""
        ...

    async def save_credential(self, row: HttpCredentialTable) -> None:
        """把改过的行写进库；改名撞上同名的 409 HTTP_CREDENTIAL_NAME_DUPLICATE。"""
        ...

    async def delete_credential(self, row: HttpCredentialTable) -> None: ...


class SqlBindingStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def hold_tool(self, tool_id: str) -> InstalledToolTable | None:
        stmt = (
            select(_T)
            .where(_T.id == tool_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def hold_tool_of(self, agent_id: uuid.UUID, binding_id: str) -> InstalledToolTable | None:
        stmt = (
            select(_T)
            .join(_B, _B.tool_id == _T.id)
            .where(_B.id == binding_id, _B.agent_id == agent_id)
            .with_for_update(read=True, of=_T)
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def lock_agent_bindings(self, agent_id: uuid.UUID) -> None:
        key = func.hashtextextended(f"{_LOCK_PREFIX}:{agent_id}", 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def list_bindings(self, agent_id: uuid.UUID) -> list[ToolBindingTable]:
        stmt = select(_B).where(_B.agent_id == agent_id).order_by(_B.created_at, _B.id)
        return list((await self._session.execute(stmt)).scalars())

    async def lock_binding(self, agent_id: uuid.UUID, binding_id: str) -> ToolBindingTable | None:
        stmt = (
            select(_B)
            .where(_B.id == binding_id, _B.agent_id == agent_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def count_bindings(self, agent_id: uuid.UUID) -> int:
        stmt = select(func.count()).select_from(_B).where(_B.agent_id == agent_id)
        return int((await self._session.execute(stmt)).scalar_one())

    async def list_aliases(self, agent_id: uuid.UUID) -> set[str]:
        stmt = select(_B.alias).where(_B.agent_id == agent_id)
        return set((await self._session.execute(stmt)).scalars())

    async def list_function_names(self, agent_id: uuid.UUID) -> set[str]:
        stmt = select(_BO.function_name).where(_BO.agent_id == agent_id)
        return set((await self._session.execute(stmt)).scalars())

    async def list_binding_operations(
        self, binding_ids: Collection[str]
    ) -> list[ToolBindingOperationTable]:
        ids = sorted(set(binding_ids))
        if not ids:
            return []
        stmt = select(_BO).where(_BO.binding_id.in_(ids)).order_by(_BO.binding_id, _BO.operation)
        return list((await self._session.execute(stmt)).scalars())

    async def list_binding_ids_with_operation(self, tool_id: str, operation: str) -> list[str]:
        stmt = (
            select(_B.id)
            .join(_BO, _BO.binding_id == _B.id)
            .where(_B.tool_id == tool_id, _BO.operation == operation)
            .order_by(_B.id)
        )
        return list((await self._session.execute(stmt)).scalars())

    async def add_binding(
        self, row: ToolBindingTable, operations: Sequence[ToolBindingOperationTable]
    ) -> None:
        try:
            async with self._session.begin_nested():
                self._session.add(row)
                # 没有声明 relationship，先写绑定再写它的操作，外键才找得到
                await self._session.flush()
                self._session.add_all(operations)
                await self._session.flush()
        except IntegrityError as exc:
            error = translate_unique_violation(exc, {ALIAS_CONSTRAINT: binding_alias_duplicate})
            if error is None:
                raise
            raise error from exc

    async def add_operations(self, rows: Sequence[ToolBindingOperationTable]) -> None:
        self._session.add_all(rows)
        await self._session.flush()

    async def remove_operations(self, binding_id: str, operations: Collection[str]) -> None:
        if not operations:
            return
        stmt = delete(_BO).where(_BO.binding_id == binding_id, _BO.operation.in_(operations))
        await self._session.execute(stmt)

    async def delete_binding(self, row: ToolBindingTable) -> None:
        await self._session.execute(delete(_B).where(_B.id == row.id))


class SqlCredentialStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_credentials(self, agent_id: uuid.UUID) -> list[HttpCredentialTable]:
        stmt = select(_C).where(_C.agent_id == agent_id).order_by(_C.name, _C.id)
        return list((await self._session.execute(stmt)).scalars())

    async def lock_credential(
        self, agent_id: uuid.UUID, credential_id: str
    ) -> HttpCredentialTable | None:
        stmt = (
            select(_C)
            .where(_C.id == credential_id, _C.agent_id == agent_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_credential(self, row: HttpCredentialTable) -> None:
        await self._guarded_flush(row)

    async def save_credential(self, row: HttpCredentialTable) -> None:
        await self._guarded_flush()

    async def delete_credential(self, row: HttpCredentialTable) -> None:
        await self._session.execute(delete(_C).where(_C.id == row.id))

    async def _guarded_flush(self, *new_rows: HttpCredentialTable) -> None:
        """在保存点里写：冲突时只回滚这一步，新加的行随保存点一起撤掉。"""
        try:
            async with self._session.begin_nested():
                self._session.add_all(new_rows)
                await self._session.flush()
        except IntegrityError as exc:
            errors = {CREDENTIAL_NAME_CONSTRAINT: http_credential_name_duplicate}
            error = translate_unique_violation(exc, errors)
            if error is None:
                raise
            raise error from exc


async def clear_binding_credentials(
    session: AsyncSession, tool_id: str
) -> list[tuple[str, uuid.UUID]]:
    """清掉这个工具各绑定自带的凭据和配置，version 加 1，返回受影响的 (binding_id, agent_id)。

    不提交，跟着调用方的事务走。per_binding 的工具的这些绑定，补上凭据之前都不能调用
    （CREDENTIAL_NOT_FOUND，运行时 TOOL_UNAVAILABLE）。函数工具的绑定：密钥配置在 secret_enc，
    提示在 secret_hints，非密钥配置在 config_override，一起清（MCP 的这两列恒为空）。
    """
    empty = literal({}, JSONB)
    stmt = (
        update(_B)
        .where(_B.tool_id == tool_id, or_(_B.secret_enc.is_not(None), _B.config_override != empty))
        .values(
            secret_enc=None,
            secret_hint=None,
            secret_hints={},
            config_override={},
            version=_B.version + 1,
            updated_at=func.now(),
        )
        .returning(_B.id, _B.agent_id)
        .execution_options(synchronize_session=False)
    )
    rows = (await session.execute(stmt)).all()
    return [(row.id, row.agent_id) for row in rows]
