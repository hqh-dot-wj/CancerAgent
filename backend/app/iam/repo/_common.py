"""IAM SQL 存储的公共部分：会话持有、时间归一化、模糊匹配、游标解析、约束冲突翻译。

写入一律用 Core 语句按顺序显式执行，不经 ORM 工作单元：IAM 表之间没有 relationship，
先 add 父行再 execute 子表语句时，父行还没 flush，会违反外键。也不把 ORM 实体载入会话，
避免 Core 语句改了行、身份映射里还是旧值。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Hashable, Iterable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from enum import Enum
from http import HTTPStatus
from typing import Any

from sqlalchemy import BigInteger, func, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.pagination import TOTAL_COUNT_CAP, CursorPayload
from app.iam.permissions import Subject, SubjectType
from app.iam.ports import DuplicateError

USER_ID_PREFIX = "usr"
GROUP_ID_PREFIX = "grp"
ROLE_ID_PREFIX = "role"
LOCAL_SOURCE = "local"

LIKE_ESCAPE = "\\"
# 名称排序按码位（UTF-8 字节序）比较：结果不随数据库区域设置变化，也与内存实现一致
BINARY_COLLATION = "C"

UNIQUE_VIOLATION = "23505"
# 唯一约束（含唯一索引）名 → DuplicateError.field
DUPLICATE_FIELDS: Mapping[str, str] = {
    "uq_app_user_username_alive": "username",
    "uq_user_group_parent_name": "group_name",
    "uq_role_name": "role_name",
}


class RepoBase:
    """各领域 mixin 共用的会话持有者。存储不提交事务，由请求级事务统一提交或回滚。"""

    def __init__(self, session: AsyncSession, *, total_cap: int = TOTAL_COUNT_CAP) -> None:
        self._session = session
        self._total_cap = total_cap


def utcnow() -> datetime:
    return datetime.now(tz=UTC)


def as_utc(value: datetime) -> datetime:
    """统一成带时区的 UTC（数据库会话时区不是 UTC 时也一样）；无时区的值按 UTC 解释。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def as_utc_or_none(value: datetime | None) -> datetime | None:
    return None if value is None else as_utc(value)


def unique[T: Hashable](values: Iterable[T]) -> list[T]:
    """去重并保持顺序，IN 列表不重复传参。"""
    return list(dict.fromkeys(values))


def subject_key(subject: Subject) -> tuple[str, str]:
    return SubjectType(subject.type).value, subject.id


def subject_keys(subjects: Iterable[Subject]) -> list[tuple[str, str]]:
    return list(dict.fromkeys(subject_key(subject) for subject in subjects))


def clean_query(q: str | None) -> str | None:
    """去掉首尾空白；空串视为不过滤。"""
    stripped = q.strip() if q is not None else ""
    return stripped or None


def like_pattern(q: str) -> str:
    """包含匹配的 LIKE 模式：转义 \\ % _，用户输入只按字面匹配。"""
    escaped = q.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
    escaped = escaped.replace("%", f"{LIKE_ESCAPE}%").replace("_", f"{LIKE_ESCAPE}_")
    return f"%{escaped}%"


def invalid_cursor() -> AppError:
    """与 decode_cursor 的错误一致：游标能解码但排序键不是合法时间，同样按无效游标处理。"""
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="INVALID_CURSOR",
        title="分页游标无效",
        detail="无法解析请求传入的分页 cursor 参数",
    )


def cursor_time(after: CursorPayload) -> datetime:
    """游标的 sort_value 是 created_at.isoformat()。"""
    try:
        return as_utc(datetime.fromisoformat(after.sort_value))
    except ValueError as exc:
        raise invalid_cursor() from exc


def plain_value(value: object) -> object:
    """修改值转成落库形式：枚举取值，时间统一成 UTC。"""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return as_utc(value)
    return value


def checked_patch(patch: Mapping[str, object], allowed: frozenset[str]) -> dict[str, Any]:
    """只放行端口声明过的字段，防止调用方借 patch 改到用户名、删除时间等列。"""
    unknown = sorted(set(patch) - allowed)
    if unknown:
        raise ValueError(f"不支持修改的字段: {', '.join(unknown)}")
    return {key: plain_value(value) for key, value in patch.items()}


def duplicate_field(exc: IntegrityError) -> str | None:
    """唯一约束冲突对应的 DuplicateError.field；其他约束错误返回 None。"""
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None)
    if sqlstate is not None and sqlstate != UNIQUE_VIOLATION:
        return None
    name = getattr(getattr(orig, "diag", None), "constraint_name", None)
    if isinstance(name, str):
        return DUPLICATE_FIELDS.get(name)
    message = str(orig)
    return next((field for key, field in DUPLICATE_FIELDS.items() if key in message), None)


@asynccontextmanager
async def guarded_write(session: AsyncSession) -> AsyncIterator[None]:
    """SAVEPOINT 包住一步写入：违反约束只回滚这一步，请求事务还能继续用。

    用户名、同级部门名、角色名重复转成 DuplicateError，其余约束错误原样抛出。
    """
    try:
        async with session.begin_nested():
            yield
    except IntegrityError as exc:
        field = duplicate_field(exc)
        if field is None:
            raise
        raise DuplicateError(field) from exc


async def take_xact_lock(session: AsyncSession, key: int) -> None:
    """取事务级咨询锁：其他事务取同一个键时排队；提交或回滚时自动释放，同一事务可重复取。

    键要显式按 bigint 传：按 Python int 推断成 INTEGER 时，超出 32 位的键会报错。
    """
    await session.execute(select(func.pg_advisory_xact_lock(literal(key, BigInteger))))
