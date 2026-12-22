"""循环节点的执行器（docs/design/agent-v1.md 第 3.4、28.5 节）。

一轮一轮地经 ctx.run_body 跑内部子图，最多 max_iterations 轮：

- 循环变量按 initial 取初值，不填为 null；每轮的容器变量是 index 和各循环变量此刻的值；
- 每轮跑完，先按 updates 的顺序更新循环变量（排在后面的看得到前面刚更新的值），
  再判断 break_condition，条件里的循环变量是更新后的值，成立就结束；
  不填 break_condition 一直跑到 max_iterations，到了上限照常结束，不算失败；
- 更新和结束条件里的引用：循环变量取此刻的值，index 是这一轮的序号，容器内节点的输出取这一轮
  跑完时的值（没跑到的为 null），容器外的照常从变量池取；
- 输出各循环变量的最终值和 iterations（跑了几轮）；
- 一轮失败，节点就失败，错误码不变，说明前加「第 n 轮：」（n 从 1 起）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent.dsl import (
    CONTAINER_INDEX,
    LOOP_ITERATIONS_OUTPUT,
    ConstValue,
    LoopNode,
    LoopUpdate,
    LoopVariable,
    Ref,
    ValueOrRef,
)
from app.runtime.engine.context import (
    BodyRound,
    NodeContext,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    VarKey,
)
from app.runtime.engine.plan import body_refs, node_of
from app.runtime.engine.render import evaluate_condition
from app.runtime.nodes.iteration import round_failure

__all__ = ["LoopExecutor"]


class LoopExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_of(node, LoopNode).config
        state = _LoopState(node.id, ctx, config.variables)
        collect = body_refs(node.node)
        for index in range(config.max_iterations):
            ctx.check_cancelled()
            values = {CONTAINER_INDEX: index, **state.variables}
            result = await ctx.run_body(BodyRound(index=index, values=values, collect=collect))
            if result.status == "failed":
                return round_failure(f"第 {index + 1} 轮", result.error)
            state.finish_round(index, result.values)
            for update in config.updates:
                state.update(update)
            condition = config.break_condition
            if condition is not None and evaluate_condition(condition, state.resolve):
                break
        outputs = {**state.variables, LOOP_ITERATIONS_OUTPUT: state.rounds}
        return NodeOutcome(status="succeeded", outputs=outputs)


class _LoopState:
    """循环变量此刻的值，和取更新、结束条件里引用的值。"""

    def __init__(self, loop_id: str, ctx: NodeContext, variables: list[LoopVariable]) -> None:
        self._loop_id = loop_id
        self._ctx = ctx
        # 名字还空着的循环变量不算，同输出声明
        self.variables: dict[str, Any] = {
            item.name: None if item.initial is None else ctx.resolve(item.initial)
            for item in variables
            if item.name
        }
        self.rounds = 0
        self._collected: Mapping[VarKey, Any] = {}

    def finish_round(self, index: int, collected: Mapping[VarKey, Any]) -> None:
        self.rounds = index + 1
        self._collected = collected

    def update(self, update: LoopUpdate) -> None:
        if update.value is not None and update.variable in self.variables:
            self.variables[update.variable] = self.resolve(update.value)

    def resolve(self, value: Ref | ValueOrRef) -> Any:
        if isinstance(value, ConstValue):
            return value.value
        if value.namespace == self._loop_id:
            # 循环变量不能叫 index（LOOP_RESERVED_NAMES）
            if value.name == CONTAINER_INDEX:
                return self.rounds - 1
            return self.variables.get(value.name)
        key = (value.namespace, value.name)
        if key in self._collected:
            return self._collected[key]
        return self._ctx.resolve(value)
