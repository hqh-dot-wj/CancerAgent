"""出网白名单的读写（docs/design/toolhub-v1.md 第 2.5、5.3、9.2 节，归 B3）。

- 新建先取 lock_rules（事务级咨询锁），数量上限在锁里查，并发新建不会超过 500 条；
- (scheme, host, port, path_prefix) 重复时唯一约束兜底：写在保存点里，冲突转成 409
  EGRESS_RULE_DUPLICATE，请求事务还能接着用。

EgressStore 是服务层用的端口，内存实现在 tests/helpers/toolhub_admin_memory.py。
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.toolhub.errors import egress_rule_duplicate
from app.toolhub.repo.bindings import translate_unique_violation
from app.toolhub.tables import EgressRuleTable

__all__ = ["EgressStore", "SqlEgressStore"]

RULE_TARGET_CONSTRAINT = "uq_egress_rule_target"
_LOCK_KEY = "toolhub.egress_rules"

_R = EgressRuleTable


class EgressStore(Protocol):
    async def lock_rules(self) -> None:
        """事务级咨询锁：白名单的新建排队，提交或回滚时释放。"""
        ...

    async def list_rules(self) -> list[EgressRuleTable]:
        """按主机、协议、端口、路径前缀排。"""
        ...

    async def count_rules(self) -> int: ...

    async def lock_rule(self, rule_id: str) -> EgressRuleTable | None: ...

    async def add_rule(self, row: EgressRuleTable) -> None:
        """同样的协议、主机、端口、路径前缀已有规则时 409 EGRESS_RULE_DUPLICATE。"""
        ...

    async def save_rule(self, row: EgressRuleTable) -> None:
        """把改过的行写进库；改成和别的规则一样时 409 EGRESS_RULE_DUPLICATE。"""
        ...

    async def delete_rule(self, row: EgressRuleTable) -> None: ...


class SqlEgressStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_rules(self) -> None:
        key = func.hashtextextended(_LOCK_KEY, 0)
        await self._session.execute(select(func.pg_advisory_xact_lock(key)))

    async def list_rules(self) -> list[EgressRuleTable]:
        stmt = select(_R).order_by(_R.host, _R.scheme, _R.port, _R.path_prefix)
        return list((await self._session.execute(stmt)).scalars())

    async def count_rules(self) -> int:
        stmt = select(func.count()).select_from(_R)
        return int((await self._session.execute(stmt)).scalar_one())

    async def lock_rule(self, rule_id: str) -> EgressRuleTable | None:
        stmt = (
            select(_R)
            .where(_R.id == rule_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_rule(self, row: EgressRuleTable) -> None:
        await self._guarded_flush(row)

    async def save_rule(self, row: EgressRuleTable) -> None:
        await self._guarded_flush()

    async def delete_rule(self, row: EgressRuleTable) -> None:
        await self._session.execute(delete(_R).where(_R.id == row.id))

    async def _guarded_flush(self, *new_rows: EgressRuleTable) -> None:
        """在保存点里写：冲突时只回滚这一步，新加的行随保存点一起撤掉。"""
        try:
            async with self._session.begin_nested():
                self._session.add_all(new_rows)
                await self._session.flush()
        except IntegrityError as exc:
            error = translate_unique_violation(exc, {RULE_TARGET_CONSTRAINT: egress_rule_duplicate})
            if error is None:
                raise
            raise error from exc
