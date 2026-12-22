"""回复节点的执行器（docs/design/agent-v1.md 第 14.6、16 节）：渲染模板，推成 delta。不会失败。

提前开始的回复节点（引擎的 ctx.answer_stream() 给出 S 的分接口）先推 S.text 之前的一段，
再跟着 S 的增量往下推，S 成功结束后渲染剩下的一段；否则输入都就绪后一次渲染全文。
多个回复节点之间的先后由引擎排：delta 经 ctx.emit 交给引擎，排在后面的先缓冲。
"""

from __future__ import annotations

from app.agent.dsl import AnswerNode
from app.runtime.engine.context import (
    NodeContext,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    RunCancelledError,
)
from app.runtime.engine.events import DeltaData, RunEventName
from app.runtime.engine.plan import node_of
from app.runtime.engine.streaming import AnswerStream, StreamingAnswerContext


class AnswerExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        stream = ctx.answer_stream() if isinstance(ctx, StreamingAnswerContext) else None
        if stream is None:
            text = ctx.render(node_of(node, AnswerNode).config.text)
            await _say(ctx, node.id, text)
        else:
            text = await _relay(ctx, node.id, stream)
        return NodeOutcome(status="succeeded", detail={"text": text})


async def _say(ctx: NodeContext, node_id: str, text: str) -> None:
    if text:
        await ctx.emit(RunEventName.DELTA, DeltaData(node_id=node_id, text=text))


async def _relay(ctx: NodeContext, node_id: str, stream: AnswerStream) -> str:
    parts = [ctx.render(stream.prefix)]
    await _say(ctx, node_id, parts[0])
    async for chunk in stream.tap.follow():
        ctx.check_cancelled()
        parts.append(chunk)
        await _say(ctx, node_id, chunk)
    if not stream.tap.ok:
        # S 没有成功结束，运行正在停下（M2.1 只有「终止」）：这个节点随之取消，错误记在 S 上
        raise RunCancelledError
    parts.append(ctx.render(stream.suffix))
    await _say(ctx, node_id, parts[-1])
    return "".join(parts)
