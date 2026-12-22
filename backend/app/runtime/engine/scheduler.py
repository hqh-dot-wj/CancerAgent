"""调度（docs/design/agent-v1.md 第 2.2、14.2、14.6、14.10 节）。

- 每条连线三种状态：未定、通、断。节点结束时给出它走的出口：选中的出口上的线标为通，其余标为断。
- 一个节点的入线全部定下来以后：至少有一条通，进入就绪队列；全部是断，标为跳过，
  它的出线也全部标为断，一路往下传。汇合就是多条入线的节点，规则相同。
- 就绪的节点用 asyncio 并发执行，同时最多 max_parallel 个；
  执行次数超过上限、整次运行超时都让运行失败。
- 执行次数按整次运行算（第 28.5 节）：主图和容器每一轮的调度器共用一个 ExecutionCount，
  截止时刻也是同一个。
- 回复节点可以提前开始（第 14.6 节）：入线里只剩一条没定，来自正在跑的智能体或大模型节点 S，
  而且模板里 S.text 之前引用的变量都已经有值。
- 节点的错误策略（重试、默认值、失败分支）由 NodeRunner 处理（engine/policy.py）：处理过的节点
  在这里就是成功结束，带上所选的出口；交到这里的失败都是「终止」，取消别的正在跑的节点，运行失败。
- 正在跑的节点和就绪队列都空了，调度结束；任务型有没有走到结束节点由调用方判断。
- 可以按存下的进度接着调度（engine/progress.py 的 Resume）：从这里往下跑（M2.2）、暂停恢复（M2.3）。
  有了结论的节点不再执行，ready 里的直接就绪，其余的按连线状态照常判定；
  resuming 里暂停中的节点直接记为运行中，交给 NodeRunner.resume_node 接着跑。
- 暂停（第 14.7 节）：节点停下以后不再启动新节点，等正在跑的节点结束或也停下，调度以 paused 结束。
  停下的节点在图上仍是运行中，它的出线保持未定；就绪了还没启动的节点由 waiting 交给调用方存下。

GraphState 只管图上的状态，不做 I/O；Scheduler 管任务，跑节点、记步骤交给 NodeRunner。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal, Protocol

from app.agent.dsl import NS_CONV, NS_SYS
from app.runtime.engine.context import NodeError
from app.runtime.engine.plan import ExecutionPlan
from app.runtime.engine.progress import GraphProgress, Resume
from app.runtime.enums import RunErrorCode, RunStatus

__all__ = [
    "INTERNAL_MESSAGE",
    "EdgeState",
    "ExecutionCount",
    "GraphState",
    "NodeResult",
    "NodeRunner",
    "NodeState",
    "Scheduler",
    "Stop",
]

logger = logging.getLogger("app.runtime.engine")

# 事件和库里只写通用说明，详情进日志（第 9.2 节 INTERNAL_ERROR）
INTERNAL_MESSAGE = "运行出现内部错误"
# 这两个命名空间开始时就有值；start 是节点，调度到别的节点时它已经跑完
_ALWAYS_SET = frozenset({NS_SYS, NS_CONV})


class NodeState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    DONE = "done"
    SKIPPED = "skipped"


class EdgeState(StrEnum):
    UNKNOWN = "unknown"
    LIVE = "live"
    DEAD = "dead"


@dataclass(frozen=True, slots=True)
class NodeResult:
    """一个节点跑完后调度要知道的：成功时走哪些出口，失败时的错误。"""

    node_id: str
    status: Literal["succeeded", "failed", "cancelled", "paused"]
    handles: tuple[str, ...] = ()
    error: NodeError | None = None


@dataclass(frozen=True, slots=True)
class Stop:
    """调度提前停下的原因：节点失败、超限、超时、取消、心跳丢失。第一个原因为准。"""

    status: RunStatus
    error: NodeError | None = None
    node_id: str | None = None


@dataclass(slots=True)
class ExecutionCount:
    """整次运行的节点执行次数（第 14.10 节）：跳过的不算，暂停后接着跑的不再算；
    容器里每一轮的每个节点各算一次，主图和各轮的调度器共用一个（第 28.5 节）。"""

    limit: int
    count: int = 0

    def take(self) -> bool:
        """再执行一个节点；已经到了上限时返回 False，不计数。"""
        if self.count >= self.limit:
            return False
        self.count += 1
        return True


class NodeRunner(Protocol):
    async def run_node(self, node_id: str, stream_source: str | None) -> NodeResult:
        """跑一个节点，记步骤、发事件、写变量池。不抛异常：被取消时抛 CancelledError。"""
        ...

    async def skip_node(self, node_id: str) -> None:
        """记一个跳过的节点：输出全为 null，步骤 skipped，只发 node.end。"""
        ...

    async def resume_node(self, node_id: str) -> NodeResult:
        """接着跑一个暂停中的节点（暂停恢复）：沿用原来的步骤。不抛异常，同 run_node。"""
        ...


class GraphState:
    """节点和连线的状态。"""

    def __init__(self, plan: ExecutionPlan) -> None:
        self._plan = plan
        self._nodes = dict.fromkeys(plan.nodes, NodeState.PENDING)
        self._edges = [EdgeState.UNKNOWN] * len(plan.edges)
        # 完成的节点选中的出口：结束时存进 run.state.graph
        self._handles: dict[str, tuple[str, ...]] = {}
        # 暂停恢复时接着跑的节点：它暂停前的文本不在新的分接口里，回复节点不跟着它提前开始
        self._resumed: frozenset[str] = frozenset()

    def status(self, node_id: str) -> NodeState:
        return self._nodes[node_id]

    def edge(self, index: int) -> EdgeState:
        return self._edges[index]

    def roots(self) -> list[str]:
        """没有入线的节点：校验过的图只有开始节点。"""
        roots = [node_id for node_id in self._plan.nodes if not self._plan.incoming[node_id]]
        for node_id in roots:
            self._nodes[node_id] = NodeState.READY
        return roots

    def mark_running(self, node_id: str) -> None:
        self._nodes[node_id] = NodeState.RUNNING

    def complete(self, node_id: str, handles: Iterable[str]) -> tuple[list[str], list[str]]:
        """节点成功：选中的出口通、其余断。返回新就绪的和新跳过的节点（跳过的按传播顺序）。"""
        self._mark_done(node_id, tuple(handles))
        return self._propagate(self._plan.targets(node_id))

    def resume(self, point: Resume) -> tuple[list[str], list[str]]:
        """按存下的进度恢复：有结论的节点照原样记下，连线状态随之推出；point.resuming 记为运行中，
        point.ready 直接就绪；其余入线已经全定的节点照常判定。返回就绪的和新跳过的节点。
        不在计划里的 id 不管。"""
        for node_id, handles in point.progress.done.items():
            if node_id in self._nodes:
                self._mark_done(node_id, handles)
        for node_id in point.progress.skipped:
            if node_id in self._nodes:
                self._skip(node_id)
        self._resumed = frozenset(node_id for node_id in point.resuming if node_id in self._nodes)
        for node_id in self._resumed:
            self._nodes[node_id] = NodeState.RUNNING
        ready = [node_id for node_id in point.ready if self._is_pending(node_id)]
        for node_id in ready:
            self._nodes[node_id] = NodeState.READY
        more, skipped = self._propagate(
            [node_id for node_id in self._nodes if self._is_pending(node_id)]
        )
        return [*ready, *more], skipped

    def _is_pending(self, node_id: str) -> bool:
        return self._nodes.get(node_id) is NodeState.PENDING

    def is_resumed(self, node_id: str) -> bool:
        """暂停恢复时接着跑的节点。"""
        return node_id in self._resumed

    def progress(self) -> GraphProgress:
        """此刻有了结论的节点：完成的带选中的出口，跳过的。"""
        done = {
            node_id: self._handles.get(node_id, ())
            for node_id, state in self._nodes.items()
            if state is NodeState.DONE
        }
        skipped = {node_id for node_id, state in self._nodes.items() if state is NodeState.SKIPPED}
        return GraphProgress(done, frozenset(skipped))

    def _mark_done(self, node_id: str, handles: tuple[str, ...]) -> None:
        self._nodes[node_id] = NodeState.DONE
        self._handles[node_id] = handles
        chosen = frozenset(handles)
        for index in self._plan.outgoing[node_id]:
            live = self._plan.edges[index].handle in chosen
            self._edges[index] = EdgeState.LIVE if live else EdgeState.DEAD

    def _propagate(self, candidates: Iterable[str]) -> tuple[list[str], list[str]]:
        ready: list[str] = []
        skipped: list[str] = []
        queue = deque(candidates)
        while queue:
            node_id = queue.popleft()
            verdict = self._verdict(node_id)
            if verdict is NodeState.READY:
                self._nodes[node_id] = NodeState.READY
                ready.append(node_id)
            elif verdict is NodeState.SKIPPED:
                self._skip(node_id)
                skipped.append(node_id)
                queue.extend(self._plan.targets(node_id))
        return ready, skipped

    def _verdict(self, node_id: str) -> NodeState | None:
        """入线全定了才有结论：有一条通就就绪，全断就跳过。"""
        if self._nodes[node_id] is not NodeState.PENDING:
            return None
        states = {self._edges[index] for index in self._plan.incoming[node_id]}
        if EdgeState.UNKNOWN in states:
            return None
        return NodeState.READY if EdgeState.LIVE in states else NodeState.SKIPPED

    def _skip(self, node_id: str) -> None:
        self._nodes[node_id] = NodeState.SKIPPED
        for index in self._plan.outgoing[node_id]:
            self._edges[index] = EdgeState.DEAD

    def early_answers(self) -> list[tuple[str, str]]:
        """现在能提前开始的回复节点和它转发的来源 S，按回复节点的输出顺序。"""
        found: list[tuple[str, str]] = []
        for answer_id in self._plan.answers:
            source = self._early_source(answer_id)
            if source is not None:
                found.append((answer_id, source))
        return found

    def _early_source(self, answer_id: str) -> str | None:
        splits = self._plan.streams.get(answer_id)
        if not splits or self._nodes[answer_id] is not NodeState.PENDING:
            return None
        open_sources = {
            self._plan.edges[index].source
            for index in self._plan.incoming[answer_id]
            if self._edges[index] is EdgeState.UNKNOWN
        }
        if len(open_sources) != 1:
            return None
        source = next(iter(open_sources))
        if source not in splits or self._nodes[source] is not NodeState.RUNNING:
            return None
        if source in self._resumed:
            return None
        return source if self._settled(splits[source].prefix_refs) else None

    def _settled(self, refs: Iterable[tuple[str, str]]) -> bool:
        """S.text 之前引用的变量都有值了：系统变量、会话变量，或者节点已经结束、跳过。"""
        finished = (NodeState.DONE, NodeState.SKIPPED)
        return all(
            namespace in _ALWAYS_SET or self._nodes.get(namespace) in finished
            for namespace, _name in refs
        )


class Scheduler:
    """一次运行（或容器的一轮，M2.4）的调度循环。"""

    def __init__(
        self,
        plan: ExecutionPlan,
        runner: NodeRunner,
        *,
        max_parallel: int,
        counter: ExecutionCount,
        deadline: float,
        clock: Callable[[], float] = time.monotonic,
        resume: Resume | None = None,
    ) -> None:
        self._plan = plan
        self._graph = GraphState(plan)
        self._resume = resume
        self._runner = runner
        self._max_parallel = max_parallel
        # 暂停恢复时接着上一段的次数，容器的各轮也计在这里：上限按整次运行算
        self._counter = counter
        self._deadline = deadline
        self._clock = clock
        self._ready: list[str] = []
        self._running: dict[asyncio.Task[NodeResult], str] = {}
        self._paused: list[str] = []
        self._stop: Stop | None = None
        self._stopped: asyncio.Future[None] | None = None

    @property
    def executions(self) -> int:
        """整次运行已经开始执行的节点数（跳过的不算，暂停后接着跑的不再算）。"""
        return self._counter.count

    @property
    def waiting(self) -> tuple[str, ...]:
        """就绪了还没启动的节点，按调度的先后；暂停时存下，恢复后直接就绪。"""
        return tuple(sorted(self._ready, key=self._plan.rank))

    def reached(self, node_id: str | None) -> bool:
        return node_id is not None and self._graph.status(node_id) is NodeState.DONE

    def progress(self) -> GraphProgress:
        return self._graph.progress()

    def stop(self, reason: Stop) -> None:
        """要求调度停下：不再启动新节点，正在跑的取消掉。只认第一个原因。"""
        if self._stop is not None:
            return
        self._stop = reason
        if self._stopped is not None and not self._stopped.done():
            self._stopped.set_result(None)

    async def run(self) -> Stop | None:
        """跑到结束；正常跑完返回 None，提前停下返回原因。"""
        self._stopped = asyncio.get_running_loop().create_future()
        if self._stop is not None:
            self._stopped.set_result(None)
        try:
            await self._begin()
            while self._stop is None:
                self._launch()
                if not self._running:
                    break
                await self._wait()
        finally:
            await self._drain()
        if self._paused:
            # 正在跑的都结束或也停下了，又没有别的原因提前停下：这一段以暂停结束
            self.stop(Stop(RunStatus.PAUSED))
        return self._stop

    async def _begin(self) -> None:
        """从开始节点起，或者按存下的进度接着调度。"""
        if self._resume is None:
            self._ready.extend(self._graph.roots())
            return
        ready, skipped = self._graph.resume(self._resume)
        self._ready.extend(ready)
        for skipped_id in skipped:
            await self._runner.skip_node(skipped_id)
        for node_id in self._resume.resuming:
            if self._graph.is_resumed(node_id):
                task = asyncio.create_task(
                    self._runner.resume_node(node_id), name=f"resume-node:{node_id}"
                )
                self._running[task] = node_id

    def _has_slot(self) -> bool:
        # 有节点停下以后不再启动新节点
        return self._stop is None and not self._paused and len(self._running) < self._max_parallel

    def _launch(self) -> None:
        self._ready.sort(key=self._plan.rank)
        while self._ready and self._has_slot():
            self._spawn(self._ready.pop(0), None)
        for answer_id, source_id in self._graph.early_answers():
            if not self._has_slot():
                return
            self._spawn(answer_id, source_id)

    def _spawn(self, node_id: str, stream_source: str | None) -> None:
        if not self._counter.take():
            message = f"节点执行次数超过上限 {self._counter.limit}"
            error = NodeError(RunErrorCode.NODE_LIMIT_EXCEEDED, message)
            self.stop(Stop(RunStatus.FAILED, error, node_id))
            return
        self._graph.mark_running(node_id)
        task = asyncio.create_task(
            self._runner.run_node(node_id, stream_source), name=f"run-node:{node_id}"
        )
        self._running[task] = node_id

    async def _wait(self) -> None:
        waiting: set[asyncio.Future[Any]] = set(self._running)
        if self._stopped is not None:
            waiting.add(self._stopped)
        timeout = max(self._deadline - self._clock(), 0.0)
        done, _pending = await asyncio.wait(
            waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        if not done:
            error = NodeError(RunErrorCode.RUN_TIMEOUT, "整次运行超时")
            self.stop(Stop(RunStatus.FAILED, error, next(iter(self._running.values()), None)))
            return
        for task in [task for task in self._running if task in done]:
            await self._settle(task)
            if self._stop is not None:
                return

    async def _settle(self, task: asyncio.Task[NodeResult]) -> None:
        node_id = self._running.pop(task)
        result = _result_of(task, node_id)
        if result.status == "cancelled":
            self.stop(Stop(RunStatus.CANCELLED))
            return
        if result.status == "failed":
            self.stop(Stop(RunStatus.FAILED, result.error, node_id))
            return
        if result.status == "paused":
            # 在图上仍是运行中：出线保持未定，下游不会就绪
            self._paused.append(node_id)
            return
        ready, skipped = self._graph.complete(node_id, result.handles)
        self._ready.extend(ready)
        for skipped_id in skipped:
            await self._runner.skip_node(skipped_id)

    async def _drain(self) -> None:
        """取消还在跑的节点，等它们记完步骤再返回。"""
        tasks = list(self._running)
        self._running.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _result_of(task: asyncio.Task[NodeResult], node_id: str) -> NodeResult:
    """NodeRunner 不该抛异常；万一抛了，按内部错误让运行失败，堆栈进日志。"""
    if task.cancelled():
        return NodeResult(node_id, "cancelled")
    error = task.exception()
    if error is not None:
        logger.error("节点任务异常退出：node=%s", node_id, exc_info=error)
        return NodeResult(
            node_id, "failed", error=NodeError(RunErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
        )
    return task.result()
