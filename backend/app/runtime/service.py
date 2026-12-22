"""runtime 模块对外的门面（docs/design/agent-v1.md 第 10.2、14 节）。

其他模块（M5 的 conversation、openapi）只经这里发起、取消、继续运行；能不能看、能不能发起由调用方
按自己的规则先判断，这里不再查。M2.1 只有调试运行和取消；正式运行、继续运行先定签名。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.service import AccessScope
from app.runtime.debug import DebugRunCreated, create_debug_run
from app.runtime.deps import ApiRuntime
from app.runtime.schemas import DebugRunCreateIn

__all__ = ["cancel_run", "resume_run", "start_debug_run", "start_run"]


async def start_debug_run(
    session: AsyncSession,
    scope: AccessScope,
    runtime: ApiRuntime,
    *,
    agent_id: str,
    data: DebugRunCreateIn,
) -> DebugRunCreated:
    """建调试运行并启动。先提交再启动：引擎用自己的会话读运行，读不到没提交的行。"""
    created = await create_debug_run(
        session, scope, runtime.deps.settings, agent_id=agent_id, data=data
    )
    await session.commit()
    await runtime.launch(created.run_id, created.kind)
    return created


async def cancel_run(runtime: ApiRuntime, run_id: uuid.UUID) -> None:
    """尽力而为：正在跑的节点到边界才停，排队、暂停中的由引擎直接结束（第 14.6 节）。"""
    await runtime.cancel(run_id)


async def start_run(
    session: AsyncSession,
    runtime: ApiRuntime,
    *,
    agent_id: str,
    created_by: str,
    inputs: Mapping[str, Any] | None,
    conversation_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """正式运行（M5）：取当前版本的快照，输入按开始节点的声明校验（inputs.validate_start_inputs），
    建 queued 的运行，提交后 runtime.launch。返回运行 id。
    """
    raise NotImplementedError("正式运行在 M5 接入")


async def resume_run(runtime: ApiRuntime, run_id: uuid.UUID) -> None:
    """暂停的运行处理完待处理项后继续（M2.3 起有工具确认、人工输入）。"""
    raise NotImplementedError("继续运行在 M2.3 接入")
