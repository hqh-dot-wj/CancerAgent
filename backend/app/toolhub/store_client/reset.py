"""cli.py store reset-trust：换仓库时清掉对旧仓库的信任（docs/design/store-v1.md 5.5）。

清掉信任的元数据，和同步状态里的版本、哈希、过期时间。下次同步从 TOOLHUB_STORE_ROOT_FILE 重新开始
信任，在那之前不能安装和升级。目录保留到下次同步成功；已经装上的工具不受影响。

正在跑的同步不用停：它写回之前会发现状态已经变了，结果作废（sync.py）。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable

from pydantic import ValidationError
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import SqlAuditSink
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.toolhub.store_client.state import lock_state, system_event
from app.toolhub.store_tables import StoreTrustedMetadataTable

__all__ = ["RESET_ACTION", "reset_trust", "run_reset_trust"]

RESET_ACTION = "toolhub.store.reset_trust"
PLAN = """将清掉信任的签名元数据，下次同步从 TOOLHUB_STORE_ROOT_FILE 重新开始信任。
同步成功之前不能安装和升级；仓库目录和已安装的工具不变。
只在平台要换一个仓库，或者仓库重新做了 root 时使用。"""
_YES = frozenset({"y", "yes"})


async def reset_trust(session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with session_factory() as session:
        state = await lock_state(session)
        summary = {
            "timestamp_version": state.timestamp_version,
            "snapshot_version": state.snapshot_version,
            "targets_version": state.targets_version,
        }
        await session.execute(delete(StoreTrustedMetadataTable))
        state.last_attempt_at = None  # 下一次定时任务马上同步，不等周期
        state.timestamp_version = None
        state.snapshot_version = None
        state.targets_version = None
        state.expires_at = None
        state.catalog_sha256 = None
        state.revocations_sha256 = None
        await SqlAuditSink(session).record(system_event(RESET_ACTION, summary))
        await session.commit()


def _confirmed(reader: Callable[[str], str]) -> bool:
    """输入 y 才继续；没有终端（读到文件尾）时当作不同意。"""
    try:
        answer = reader("确认执行？输入 y 继续：")
    except EOFError:
        return False
    return answer.strip().lower() in _YES


async def _run(settings: Settings) -> None:
    db = DatabaseManager(settings)
    try:
        await reset_trust(db.session_factory)
    finally:
        await db.dispose()


def run_reset_trust(*, assume_yes: bool, reader: Callable[[str], str] = input) -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        print(f"环境配置不完整：{exc}", file=sys.stderr)
        return 1
    print(PLAN)
    if not assume_yes and not _confirmed(reader):
        print("已取消")
        return 1
    # psycopg 异步模式不支持 Windows 默认的 Proactor 事件循环；其他平台本来就是 Selector
    asyncio.run(_run(settings), loop_factory=asyncio.SelectorEventLoop)
    print("已清掉信任的元数据")
    return 0
