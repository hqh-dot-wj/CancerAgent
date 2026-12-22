"""迭代节点的执行器（docs/design/agent-v1.md 第 3.4、28.5 节）。

对 items 的每一项经 ctx.run_body 跑一轮，同时最多 parallelism 轮，结果按项的顺序收集 output 的值。

- items 取到 null 按空列表算，输出 []；不是数组按 OUTPUT_INVALID 失败（发布校验本该拦下）；
  超过 100 项报 ITERATION_TOO_MANY_ITEMS；
- 某一轮失败时按 on_item_error：terminate 取消别的轮，节点失败，错误码不变，说明前加「第 n 项：」
  （n 从 1 起）；skip 丢掉这一项；null 这一项记为 null。
  运行级的错误（超时、超过执行次数或 token 上限、中断）不看 on_item_error，一律照 terminate；
- 这一轮跑完，output 引用的节点没跑到（比如在没走到的分支上），这一项是 null；
- 运行被取消时 run_body 抛 RunCancelledError，别的轮随之取消。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import Any

from app.agent.dsl import (
    CONTAINER_INDEX,
    ITERATION_ITEM,
    ITERATION_ITEMS_MAX,
    ITERATION_OUTPUT,
    IterationConfig,
    IterationNode,
)
from app.runtime.engine.context import (
    BodyResult,
    BodyRound,
    NodeContext,
    NodeError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    VarKey,
    failed,
)
from app.runtime.engine.plan import node_of
from app.runtime.engine.policy import is_run_level
from app.runtime.enums import RunErrorCode

__all__ = ["IterationExecutor", "round_failure"]

INTERNAL_ROUND_MESSAGE = "这一轮没有给出错误"


def round_failure(position: str, error: NodeError | None) -> NodeOutcome:
    """容器节点因为一轮失败而失败：错误码不变，说明前加上是第几项、第几轮。"""
    error = error or NodeError(RunErrorCode.INTERNAL_ERROR, INTERNAL_ROUND_MESSAGE)
    return failed(error.code, f"{position}：{error.message}")


class IterationExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_of(node, IterationNode).config
        items = None if config.items is None else ctx.resolve(config.items)
        if items is None:
            items = []
        if not isinstance(items, list):
            return failed(RunErrorCode.OUTPUT_INVALID, "迭代的列表不是数组")
        if len(items) > ITERATION_ITEMS_MAX:
            message = f"列表有 {len(items)} 项，超过上限 {ITERATION_ITEMS_MAX}"
            return failed(RunErrorCode.ITERATION_TOO_MANY_ITEMS, message)
        collect: tuple[VarKey, ...] = ()
        if config.output is not None:
            collect = ((config.output.namespace, config.output.name),)
        rounds = [
            BodyRound(
                index=index,
                values={ITERATION_ITEM: item, CONTAINER_INDEX: index},
                collect=collect,
                total=len(items),
            )
            for index, item in enumerate(items)
        ]
        results = await _Rounds(ctx, config).run(rounds)
        # 先跑完的在前；同时跑完的按项的顺序
        stopped = next((index for index, result in results.items() if _stops(result, config)), None)
        if stopped is not None:
            return round_failure(f"第 {stopped + 1} 项", results[stopped].error)
        output = _collected(config, [results[index] for index in range(len(rounds))], collect)
        return NodeOutcome(status="succeeded", outputs={ITERATION_OUTPUT: output})


def _stops(result: BodyResult, config: IterationConfig) -> bool:
    """这一轮的失败要让迭代失败：terminate，或者运行级的错误。"""
    if result.status != "failed":
        return False
    return config.on_item_error == "terminate" or result.error is None or is_run_level(result.error)


def _collected(
    config: IterationConfig, results: Sequence[BodyResult], collect: tuple[VarKey, ...]
) -> list[Any]:
    """按项的顺序收集；失败的项 skip 时丢掉，null 时记为 null。"""
    output: list[Any] = []
    for result in results:
        if result.status == "failed" and config.on_item_error == "skip":
            continue
        succeeded = result.status == "succeeded"
        output.append(result.values.get(collect[0]) if succeeded and collect else None)
    return output


class _Rounds:
    """同时最多跑 parallelism 轮；有一轮要让迭代失败时取消别的轮，不再开新的。"""

    def __init__(self, ctx: NodeContext, config: IterationConfig) -> None:
        self._ctx = ctx
        self._config = config
        self._running: dict[asyncio.Task[BodyResult], int] = {}

    async def run(self, rounds: Sequence[BodyRound]) -> Mapping[int, BodyResult]:
        """跑完为止，返回 {第几项: 结果}；提前停下时只有跑完的那些。"""
        results: dict[int, BodyResult] = {}
        waiting = list(reversed(rounds))
        stopped = False
        try:
            while not stopped and (waiting or self._running):
                self._fill(waiting)
                done, _pending = await asyncio.wait(
                    self._running, return_when=asyncio.FIRST_COMPLETED
                )
                for task in sorted(done, key=self._running.__getitem__):
                    index = self._running.pop(task)
                    results[index] = task.result()
                    stopped = stopped or _stops(results[index], self._config)
        finally:
            await self._cancel()
        return results

    def _fill(self, waiting: list[BodyRound]) -> None:
        self._ctx.check_cancelled()
        while waiting and len(self._running) < self._config.parallelism:
            body_round = waiting.pop()
            task = asyncio.create_task(
                self._ctx.run_body(body_round), name=f"body-round:{body_round.index}"
            )
            self._running[task] = body_round.index

    async def _cancel(self) -> None:
        """取消还在跑的轮，等它们给内部步骤收完尾。"""
        tasks = list(self._running)
        self._running.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
