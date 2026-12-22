"""大模型节点的执行器（docs/design/agent-v1.md 第 3.2、16 节）。

一次调用，不带工具。消息按第 10.2 节的顺序组装：系统提示词、资料区（context 引用的上游结果）、
历史、用户消息。被流式回复引用时用 chat_stream，否则用 chat。
kind = json 时按字段生成 JSON Schema 作为 response_format，输出在本地按声明校验，
不符时 OUTPUT_INVALID；text 始终是模型的原始输出。
"""

from __future__ import annotations

from typing import Any

from app.agent.dsl import JsonResponseFormat, LlmConfig
from app.runtime.engine.context import (
    NodeContext,
    NodeExecutionError,
    NodeOutcome,
    NonPausingExecutor,
    PlannedNode,
    failed,
)
from app.runtime.harness.calls import CallLog, call_model, chat_request, node_config
from app.runtime.harness.prompting import Prompt, assemble
from app.runtime.harness.references import context_materials
from app.runtime.harness.structured import (
    fields_schema,
    json_format,
    parse_json_object,
    validate_fields,
)

SCHEMA_NAME = "llm_output"


async def _run(ctx: NodeContext, config: LlmConfig, log: CallLog) -> NodeOutcome:
    context = config.context
    materials = context_materials(ctx.resolve(context)) if context is not None else ()
    prompt = assemble(
        Prompt(
            query=ctx.render(config.prompt),
            system=ctx.render(config.system_prompt),
            references=tuple(material.reference for material in materials),
            history=ctx.history(config.history_turns),
        )
    )
    declared = config.response_format
    fields = declared.fields if isinstance(declared, JsonResponseFormat) else None
    schema = json_format(fields_schema(fields), SCHEMA_NAME) if fields is not None else None
    request = chat_request(
        ctx,
        config.model,
        prompt.messages,
        fallback_models=config.fallback_models,
        max_output_tokens=config.max_output_tokens,
        response_format=schema,
    )
    reply = await call_model(ctx, request, log, stream=ctx.streams_text())
    outputs: dict[str, Any] = {"text": reply.text}
    if fields is not None:
        outputs.update(validate_fields(parse_json_object(reply.text), fields))
    return NodeOutcome(
        status="succeeded",
        outputs=outputs,
        usage=log.total,
        detail={"history_turns": prompt.history_used, "steps": log.steps},
    )


class LlmExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, LlmConfig)
        log = CallLog()
        try:
            return await _run(ctx, config, log)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, usage=log.total, detail={"steps": log.steps})
