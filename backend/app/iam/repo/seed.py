"""内置角色种子：按权限目录里的 DEFAULT_ROLES 补齐缺失的角色（测试与命令行用）。

生产库的初始角色由迁移写入；这里只补「还不存在」的角色，已存在的角色（包括被管理员改过权限的）
保持原样，不会把管理员删掉的权限码加回去。不提交事务。
"""

from __future__ import annotations

from sqlalchemy import insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.permissions import DEFAULT_ROLES
from app.iam.repo._common import utcnow
from app.iam.tables import RolePermissionTable, RoleTable


async def ensure_default_roles(session: AsyncSession) -> None:
    now = utcnow()
    roles = [
        {
            "id": seed.id,
            "name": seed.name,
            "description": seed.description,
            "is_system": seed.is_system,
            "created_at": now,
            "updated_at": now,
        }
        for seed in DEFAULT_ROLES
    ]
    # 不指定冲突目标：id 或角色名已被占用都跳过
    stmt = pg_insert(RoleTable).values(roles).on_conflict_do_nothing().returning(RoleTable.id)
    created = set((await session.execute(stmt)).scalars().all())
    permissions = [
        {"role_id": seed.id, "permission": code}
        for seed in DEFAULT_ROLES
        if seed.id in created
        for code in sorted(seed.permissions)
    ]
    if permissions:
        await session.execute(insert(RolePermissionTable).values(permissions))
