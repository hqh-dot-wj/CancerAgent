"""参数提取节点的执行器（docs/design/agent-v1.md 第 3.2、16 节）。

按参数生成 JSON Schema 做结构化输出：每个参数都可以为 null，找不到就空着，免得模型硬编一个；
输出在本地按声明校验，不符时 OUTPUT_INVALID。只有空白的字符串也算没提取到，记为 null。
missing 列出没提取到的必填参数。参数的名字、类型和说明是搭建者写的常量，和指令一起放进系统消息；
query 放进用户消息。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.agent.dsl import FieldDecl, ParameterExtractorConfig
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
from app.runtime.harness.structured import (
    declared_fields,
    fields_schema,
    json_format,
    parse_json_object,
    validate_fields,
)

SCHEMA_NAME = "parameters"
MISSING = "missing"
_INTRO = (
    "从用户的文本里提取下面的参数，只输出 JSON 对象，键是参数名；"
    "文本里没有的参数填 null，不要猜测。"
)


def _parameter_line(decl: FieldDecl) -> str:
    flags = f"{decl.type.value}，必填" if decl.required else decl.type.value
    line = f"- {decl.name}（{flags}）"
    text = decl.description or decl.label
    return f"{line}：{text}" if text else line


def _system(parameters: Sequence[FieldDecl], instruction: str) -> str:
    lines = [_INTRO, "参数：", *(_parameter_line(decl) for decl in parameters)]
    if instruction:
        lines += ["补充说明：", instruction]
    return "\n".join(lines)


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


async def _run(ctx: NodeContext, config: ParameterExtractorConfig, log: CallLog) -> NodeOutcome:
    parameters = declared_fields(config.parameters)
    prompt = assemble(
        Prompt(
            query=ctx.render(config.query),
            system=_system(parameters, ctx.render(config.instruction)),
        )
    )
    schema = fields_schema(parameters, all_nullable=True)
    request = chat_request(
        ctx, config.model, prompt.messages, response_format=json_format(schema, SCHEMA_NAME)
    )
    reply = await call_model(ctx, request, log, stream=False)
    extracted = validate_fields(parse_json_object(reply.text), parameters, all_nullable=True)
    values = {name: _blank_to_none(value) for name, value in extracted.items()}
    missing = [decl.name for decl in parameters if decl.required and values[decl.name] is None]
    log.annotate(missing=missing)
    return NodeOutcome(
        status="succeeded",
        outputs={**values, MISSING: missing},
        usage=log.total,
        detail={"steps": log.steps},
    )


class ParameterExtractorExecutor(NonPausingExecutor):
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_config(node, ParameterExtractorConfig)
        log = CallLog()
        try:
            return await _run(ctx, config, log)
        except NodeExecutionError as exc:
            return failed(exc.code, exc.message, usage=log.total, detail={"steps": log.steps})
