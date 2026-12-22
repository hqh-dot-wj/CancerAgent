"""问题分类节点的执行器（docs/design/agent-v1.md 第 3.2、16 节）。

结构化输出 {class_id}，取值限定为各类别的 id。类别的名称和说明是搭建者写的常量，和指令一起放进
系统消息；query 放进用户消息。出口就是选中类别的 id。
输出不是要求的 JSON 时 OUTPUT_INVALID，给出的类别不在列表里时 CLASSIFIER_NO_MATCH，两个都可重试。
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from app.agent.dsl import NODE_ID_MAX_LENGTH, QuestionClass, QuestionClassifierConfig
from app.runtime.engine.context import (
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.enums import RunErrorCode
from app.runtime.harness.calls import CallLog, call_model, chat_request, node_config
from app.runtime.harness.prompting import Prompt, assemble
from app.runtime.harness.structured import json_format, parse_json_object

SCHEMA_NAME = "question_class"
CLASS_ID = "class_id"
_INTRO = '判断用户的问题属于下面哪个类别，只输出 JSON，格式是 {"class_id": "类别 id"}。'


def _class_line(item: QuestionClass) -> str:
    text = "。".join(part for part in (item.name, item.description) if part)
    return f"- {item.id}：{text}" if text else f"- {item.id}"


def _system(classes: Sequence[QuestionClass], instruction: str) -> str:
    lines = [_INTRO, "类别：", *(_class_line(item) for item in classes)]
    if instruction:
        lines += ["补充说明：", instruction]
    return "\n".join(lines)


def _schema(ids: Collection[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {CLASS_ID: {"type": "string", "enum": list(ids)}},
        "required": [CLASS_ID],
        "additionalProperties": False,
    }


def _picked(text: str, ids: Collection[str]) -> str:
    """JSON 对象里的 class_id；退回纯文本的模型直接写出 id 的也认。id 都是小写。"""
    bare = text.strip().strip('"').strip().lower()
    if bare in ids:
        return bare
    value = parse_json_object(text).get(CLASS_ID)
    if not isinstance(value, str):
        raise NodeExecutionError(RunErrorCode.OUTPUT_INVALID, "分类结果里没有 class_id")
    return value.strip().lower()


async def _run(ctx: NodeContext, config: QuestionClassifierConfig, log: CallLog) -> NodeOutcome:
    by_id = {item.id: item for item in config.classes}
    if not by_id:
        raise NodeExecutionError(RunErrorCode.CLASSIFIER_NO_MATCH, "没有配置类别")
    prompt = assemble(
        Prompt(
            query=ctx.render(config.query),
            system=_system(config.classes, ctx.render(config.instruction)),
            history=ctx.history(config.history_turns),
        )
    )
    request = chat_request(
        ctx,
        config.model,
        prompt.messages,
        response_format=json_format(_schema(by_id), SCHEMA_NAME),
    )
    reply = await call_model(ctx, request, log, stream=False)
    class_id = _picked(reply.text, by_id)
    chosen = by_id.get(class_id)
    if chosen is None:
        shown = class_id[:NODE_ID_MAX_LENGTH]
        raise NodeExecutionError(
            RunErrorCode.CLASSIFIER_NO_MATCH, f"模型给出的类别 {shown} 不在类别里"
        )
    log.annotate(class_id=chosen.id)
    return NodeOutcome(
        status="succeeded",
        outputs={"class_id": chosen.id, "class_name": chosen.name},
        handles=(chosen.id,),
        usage=log.total,
        detail={"history_turns": prompt.history_used, "steps": log.steps},
    )


class QuestionClassifierExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, QuestionClassifierConfig)
        log = CallLog()
        try:
            return await _run(ctx, config, log)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, usage=log.total, detail={"steps": log.steps})
