"""IAM 的 SQL 存储：app.iam.ports.IamStore 的 PostgreSQL 实现。

- 每个请求一个 AsyncSession，存储只执行语句、不提交，由请求级事务统一提交或回滚；
- 写入用 Core 语句按外键依赖顺序立即执行（不经 ORM 工作单元），约束冲突在调用处就暴露；
- 可能撞唯一约束的写入包在 SAVEPOINT 里，冲突转成 DuplicateError 后请求事务仍可继续用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.iam.repo.grants import GrantRepo
from app.iam.repo.groups import GroupRepo
from app.iam.repo.roles import RoleRepo
from app.iam.repo.seed import ensure_default_roles
from app.iam.repo.users import UserRepo

if TYPE_CHECKING:
    from app.iam.ports import IamStore

__all__ = ["SqlAlchemyIamStore", "ensure_default_roles"]


class SqlAlchemyIamStore(UserRepo, GroupRepo, RoleRepo, GrantRepo):
    """SqlAlchemyIamStore(session, *, total_cap=TOTAL_COUNT_CAP)；total_cap 只为测试调小。"""


if TYPE_CHECKING:
    # 让 mypy 校验整个类满足 IamStore 协议
    _PROTOCOL_CHECK: type[IamStore] = SqlAlchemyIamStore
