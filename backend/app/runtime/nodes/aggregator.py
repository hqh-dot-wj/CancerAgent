"""聚合节点的执行器（docs/design/agent-v1.md 第 3.4、28.5 节）。

每组一个同名输出：

- first：取第一个有值的引用，都没值为 null；
- all：各引用里有值的按引用的顺序组成数组，都没值为 []。

没值就是 null：没走到的分支上的节点被跳过，输出都是 null。
数组里不能有 null（第 2.4 节），所以 all 丢掉没值的，不记 null。名字还空着的组不算，同输出声明。
"""

from __future__ import annotations

from typing import Any

from app.agent.dsl import AggregatorGroup, AggregatorNode
from app.runtime.engine.context import NodeContext, NodeOutcome, NonPausingExecutor, PlannedNode
from app.runtime.engine.plan import node_of

__all__ = ["AggregatorExecutor"]


class AggregatorExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        groups = node_of(node, AggregatorNode).config.groups
        outputs = {group.name: _aggregate(group, ctx) for group in groups if group.name}
        return NodeOutcome(status="succeeded", outputs=outputs)


def _aggregate(group: AggregatorGroup, ctx: NodeContext) -> Any:
    present = [value for value in map(ctx.resolve, group.refs) if value is not None]
    if group.mode == "first":
        return present[0] if present else None
    return present
