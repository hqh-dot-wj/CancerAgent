"""读已安装的包（docs/design/store-v1.md 7.1、第 9 节）：当前版本的行和制品，函数包和技能共用。

- 当前版本按 installed_tool.package_version 找那一行，每次都查，不缓存。被吊销时这一行的状态是
  revoked，工具也是 revoked，前面的 binding_issue 已经挡住；
- 制品在对象存储里，每次读出来都核对 sha256（packages/archives.py）。读不出来报 TOOL_UNAVAILABLE，
  原因只进日志；读的时候运行的剩余时间用完了，按超时结束。
"""

from __future__ import annotations

import asyncio
import logging

from app.toolhub.enums import CallErrorCode
from app.toolhub.execution.call_effects import DEADLINE_PASSED, Stop
from app.toolhub.execution.reading import ExecutionBase
from app.toolhub.execution.rows import PackageVersionRow
from app.toolhub.packages.ports import ArchiveUnavailableError, PackageArchives
from app.toolhub.tables import InstalledToolTable

__all__ = ["PackageReader", "missing_version"]

logger = logging.getLogger(__name__)

_UNREADABLE = Stop(CallErrorCode.TOOL_UNAVAILABLE, "读不到已安装的包，请管理员重新安装")


class PackageReader:
    def __init__(self, base: ExecutionBase, archives: PackageArchives) -> None:
        self._base = base
        self._archives = archives

    async def version(self, tool: InstalledToolTable) -> PackageVersionRow | None:
        """当前版本；版本号用取数时读到的，和操作的定义是同一时刻的。"""
        if tool.package_version is None:
            return None
        async with self._base.reader.read() as (_, repo):
            return await repo.load_package_version(tool.id, tool.package_version)

    async def archive(self, object_key: str, sha256: str, *, deadline: float) -> bytes | Stop:
        try:
            async with asyncio.timeout(deadline - self._base.clock()):
                return await self._archives.read(object_key, sha256)
        except TimeoutError:
            return DEADLINE_PASSED
        except ArchiveUnavailableError:  # 原因 archives 已经记过日志
            return _UNREADABLE


def missing_version(tool: InstalledToolTable) -> Stop:
    """库里没有当前版本，或者它的清单里没有要调的操作：数据坏了，记下来查。"""
    extra = {"tool": tool.id, "package_version": tool.package_version}
    logger.error("toolhub.call.package_version_missing", extra=extra)
    return _UNREADABLE
