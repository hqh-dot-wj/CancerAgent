"""评测作业任务（第二轮 T3，docs/design/knowledge-v1.md 第 8.5 节）。

run_eval_job、reconcile_eval_runs。

任务名取自 app.knowledge.task_names，用 app.core.worker_runtime.register_task 注册；函数体只把参数
转成类型，交给 run_knowledge_task 在 worker 的常驻事件循环里执行（eval_runs）。两个任务都进默认
队列；beat 每分钟调一次 reconcile_eval_runs。

不登记 autoretry：出错重试由作业自己计数（放回 queued、延迟重投，3 次为限），任务本身异常退出时
（比如认领时数据库不通）作业行不变，巡检会补投。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict

from app.core.worker_runtime import register_task
from app.knowledge import eval_runs, task_names
from app.knowledge.runtime import run_knowledge_task

__all__ = ["reconcile_eval_runs", "run_eval_job"]

logger = logging.getLogger(__name__)

INVALID_ARGUMENT = "invalid"
# 评测最多 100 条用例，比全局的 300 秒软超时长；硬超时也要短于 30 分钟的作业租约，免得租约过期后
# 巡检补投的同时，旧任务还在跑
RUN_SOFT_TIME_LIMIT_SECONDS = 20 * 60
RUN_TIME_LIMIT_SECONDS = 22 * 60


def _parse_id(raw: object) -> uuid.UUID | None:
    """参数不是合法 id 时记日志、放弃：重试也不会变好。"""
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        logger.warning("评测作业任务的参数不是合法的 id: %r", raw)
        return None


@register_task(
    task_names.RUN_EVAL_JOB,
    soft_time_limit=RUN_SOFT_TIME_LIMIT_SECONDS,
    time_limit=RUN_TIME_LIMIT_SECONDS,
)
def run_eval_job(run_id: str) -> str:
    parsed = _parse_id(run_id)
    if parsed is None:
        return INVALID_ARGUMENT
    outcome = run_knowledge_task(lambda ctx: eval_runs.execute_eval_run(ctx, parsed))
    return outcome.value


@register_task(task_names.RECONCILE_EVAL_RUNS)
def reconcile_eval_runs() -> dict[str, int]:
    """返回补投和记失败的条数，进 Celery 结果便于排查。"""
    report = run_knowledge_task(eval_runs.reconcile_eval_runs)
    return asdict(report)
