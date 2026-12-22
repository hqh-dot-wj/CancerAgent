"""恢复（docs/design/agent-v1.md 第 14.1、14.7 节）：engine.resume 的实现。

待处理项全部处理完以后，接口或巡检用带条件的 UPDATE 把运行从 paused 改回 running
（runtime/pending.py），然后启动恢复。这里：

1. 恢复认领：running、state.paused 还在的运行，清掉 state.paused（engine/runs.py 的 claim_resume）；
   认领不到直接返回，重复投递、重复调用都只有一方接着跑；
2. 准备：快照、发起人、调试会话的历史，变量池、图上的进度和暂停的现场从 run.state 读回来
   （engine/prepare.py 的 prepare_resume）；
3. 接着调度：暂停中的节点沿用原来的步骤，连同处理结果交回执行器；截止时刻按暂停时剩下的时间重算。
   之后的执行、再次暂停、收尾和开始时一样（launcher.drive），只是不再发 run.start。
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from app.runtime.engine.launcher import Launch, drive
from app.runtime.engine.prepare import prepare_resume
from app.runtime.engine.runs import claim_resume

if TYPE_CHECKING:
    from app.runtime.engine import EngineDeps

__all__ = ["resume_run"]


async def resume_run(run_id: uuid.UUID, deps: EngineDeps) -> bool:
    """认领不到（不存在、不在等恢复、已被认领）返回 False。"""
    resumed = await claim_resume(deps.session_factory, run_id)
    if resumed is None:
        return False
    await drive(Launch(resumed.run, lambda: prepare_resume(resumed, deps), resumed=True), deps)
    return True
