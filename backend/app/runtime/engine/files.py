"""技能产出的文件（docs/design/store-v1.md 10.5、11.3）：NodeContext 存、取文件的实现。

- 存：每个文件在 run_file 记一行，用自己的短事务立即写。步骤是攒批写的，等不得：文件值一交出去，
  下游节点就要按它来取。
- 取：一次查完。只认这次运行的发起人自己发起的运行产出的文件：本次运行、上下级运行、从这里往下跑时
  的基准运行都是他发起的，别人的取不到。文件值来自变量池，除了 id 都不可信。
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.utils import utcnow
from app.runtime.engine.context import FileValue, InputFile, NodeExecutionError, RunMeta
from app.runtime.enums import RunErrorCode
from app.runtime.tables import FILE_ID_MAX_LENGTH, RUN_FILE_ID_PREFIX, RunFileTable, RunTable
from app.toolhub.service import SkillInputFile, SkillOutputFile

__all__ = ["INPUT_FILE_MISSING_MESSAGE", "EngineRunFiles"]

INPUT_FILE_MISSING_MESSAGE = "输入文件已经过期或不存在"
_FILE_ID = re.compile(rf"{RUN_FILE_ID_PREFIX}_[0-9A-Za-z_-]+")


def _file_id(value: Any) -> str | None:
    """文件值里的 id；不像 run_file 的 id 的不拿去查库。"""
    raw = value.get("id") if isinstance(value, Mapping) else None
    if not isinstance(raw, str) or len(raw) > FILE_ID_MAX_LENGTH:
        return None
    return raw if _FILE_ID.fullmatch(raw) else None


def _missing() -> NodeExecutionError:
    return NodeExecutionError(RunErrorCode.TOOL_FAILED, INPUT_FILE_MISSING_MESSAGE)


def _file_value(file: SkillOutputFile) -> FileValue:
    return {"id": file.id, "name": file.name, "mime_type": file.mime_type, "size": file.size}


def _input_file(row: RunFileTable) -> InputFile:
    source = SkillInputFile(
        name=row.name, object_key=row.object_key, size=row.size, sha256=row.sha256
    )
    return InputFile(source=source, mime_type=row.mime_type)


class EngineRunFiles:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        retention_days: int,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._session_factory = session_factory
        self._retention = timedelta(days=retention_days)
        self._now = now

    async def save(
        self, meta: RunMeta, step_id: str, files: Sequence[SkillOutputFile]
    ) -> tuple[FileValue, ...]:
        now = self._now()
        rows = [
            RunFileTable(
                id=file.id,
                run_id=uuid.UUID(meta.run_id),
                step_id=uuid.UUID(step_id),
                name=file.name,
                mime_type=file.mime_type,
                size=file.size,
                sha256=file.sha256,
                object_key=file.object_key,
                created_at=now,
                expires_at=now + self._retention,
            )
            for file in files
        ]
        async with self._session_factory() as session:
            session.add_all(rows)
            await session.commit()
        return tuple(_file_value(file) for file in files)

    async def load(self, meta: RunMeta, values: Sequence[Any]) -> tuple[InputFile, ...]:
        wanted: dict[str, None] = {}
        for value in values:
            file_id = _file_id(value)
            if file_id is None:
                raise _missing()
            wanted[file_id] = None
        if not wanted:
            return ()
        stmt = (
            select(RunFileTable)
            .join(RunTable, RunTable.id == RunFileTable.run_id)
            .where(
                RunFileTable.id.in_(wanted),
                RunTable.created_by == meta.principal.user_id,
                RunFileTable.purged_at.is_(None),
                RunFileTable.expires_at > self._now(),
            )
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).scalars().all()
        found = {row.id: _input_file(row) for row in rows}
        if len(found) < len(wanted):
            raise _missing()
        return tuple(found[file_id] for file_id in wanted)
