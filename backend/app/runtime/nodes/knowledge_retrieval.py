"""知识检索节点的执行器（docs/design/agent-v1.md 第 3.2、16 节）。

调检索服务，结果写进 result，发 retrieval.done。没检索到时 result 是空数组，节点仍算成功，
由下游的条件或智能体节点的 no_hit_policy 处理；这次查询照样记进待优化问题池（零命中）。
节点没有历史轮数的配置，检索不带历史。检索出错时 RETRIEVAL_FAILED。
"""

from __future__ import annotations

from app.agent.dsl import KnowledgeRetrievalConfig
from app.runtime.engine.context import (
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.engine.events import RetrievalDoneData, RunEventName
from app.runtime.harness.calls import node_config
from app.runtime.harness.references import citation_of, retrieve


class KnowledgeRetrievalExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, KnowledgeRetrievalConfig)
        query = ctx.render(config.query)
        try:
            found = await retrieve(ctx, kb_ids=config.kb_ids, query=query, options=config.options)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, detail={"query": query})
        citations = [citation_of(item) for item in found.items]
        await ctx.emit(
            RunEventName.RETRIEVAL_DONE,
            RetrievalDoneData(node_id=node.id, citations=citations),
        )
        return NodeOutcome(
            status="succeeded",
            outputs={"result": [item.model_dump(mode="json") for item in found.items]},
            detail={"retrieval": found.detail},
        )
