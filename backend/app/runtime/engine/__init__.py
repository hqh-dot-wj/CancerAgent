"""图引擎：对外只有开始、恢复、取消三个入口（docs/design/agent-v1.md 第 14.1 节）。

`run.status` 的每次转换都是带条件的 UPDATE（`… WHERE status = 原状态`），并发时只有一方成功。
对话型在 api 进程的后台协程里跑，任务型在 worker 的 runtime 队列里跑（第 14.11 节）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Snapshot
from app.core.config import Settings
from app.core.redis import RunEventStream
from app.runtime.engine.context import NodeError, RuntimeModelHub, RuntimeRetrieval
from app.toolhub.service import ToolhubService

__all__ = ["AccessCheck", "EngineDeps", "cancel", "resume", "start"]

logger = logging.getLogger("app.runtime.engine")

# 运行时复查（第 13.4 节，runtime/access.py）：按快照的资源清单和发布人的权限再查一遍。
# 第三个参数是这次运行的智能体 id：工具绑定、HTTP 目标按智能体查。
# 不通过时返回运行错误（REPUBLISH_REQUIRED、MODEL_UNAVAILABLE、TOOL_UNAVAILABLE），通过返回 None
AccessCheck = Callable[[AsyncSession, Snapshot, str], Awaitable[NodeError | None]]


@dataclass(frozen=True, slots=True)
class EngineDeps:
    """引擎要的外部依赖；api 进程和 worker 各自装配一份（runtime/deps.py）。

    model_hub、retrieval、toolhub 是门面：每次调用自己开短会话，一次运行可能跑几分钟，
    不能占着请求的会话。
    """

    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    events: RunEventStream
    model_hub: RuntimeModelHub
    retrieval: RuntimeRetrieval
    toolhub: ToolhubService
    access_check: AccessCheck


async def start(run_id: uuid.UUID, deps: EngineDeps) -> None:
    """读运行和快照，复查资源，编译执行计划，初始化变量池，状态改为 running，发 run.start，
    开始调度。认领不到（不存在、已结束、已被认领）直接返回，消息重投、重复调用都不会重复执行。

    对话型的运行可以直接建成 running（带 heartbeat_at）：认领看的是 state 里的引擎标记。

    待处理项处理完、等着恢复的运行也从这里接着跑（同 resume）：api 进程启动运行的路径
    （对话型的后台协程、任务型的 execute_run）恢复时照样能用。
    """
    # 在函数里导入：执行器（app.runtime.nodes）依赖 engine.context，顶层导入会循环
    from app.runtime.engine.launcher import start_run
    from app.runtime.engine.resuming import resume_run

    if not await start_run(run_id, deps) and not await resume_run(run_id, deps):
        logger.info("运行不用执行（不存在、已结束或已被认领）：%s", run_id)


async def resume(run_id: uuid.UUID, deps: EngineDeps) -> None:
    """读 run.state，把暂停中的节点连同处理结果交回执行器，接着调度（M2.3）。

    只认待处理项已经处理完、改回 running、还没被认领的运行；别的直接返回。
    """
    from app.runtime.engine.resuming import resume_run

    if not await resume_run(run_id, deps):
        logger.info("运行不用恢复（不存在、不在等恢复或已被认领）：%s", run_id)


async def cancel(run_id: uuid.UUID, deps: EngineDeps) -> None:
    """写取消标记；queued 和 paused 的运行直接改为 cancelled 并发 run.end。

    running 的运行由引擎在 0.5 秒内看到标记，取消正在跑的节点，运行改为 cancelled，发 run.end。
    """
    from app.runtime.engine.launcher import cancel_run

    await cancel_run(run_id, deps)
