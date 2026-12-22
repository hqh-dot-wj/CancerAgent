"""人工输入节点的执行器（docs/design/agent-v1.md 第 3.3、5.3、14.7、16 节）。

- run：标题原样，content 按模板渲染；字段的默认值（常量或引用）此刻取值，类型和字段对不上的当作
  没有默认值。返回 paused 和一项 HumanInputItem（按 timeout_minutes 截止，不超过平台上限），
  resume_data 里记下这一项的 item_id 和各字段的默认值。
- resume：提交了就输出提交的值（接口已经按表单校验过；没填的取默认值），action 是按钮 id，
  走按钮 id 的出口；超时输出各字段的默认值（没有默认值为 null），action 是 timeout，
  走 timeout 出口。
- 交回来的处理结果对不上这一项（item_id 不同、没有结果）是引擎的错，抛 RuntimeError。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.agent.dsl import HANDLE_TIMEOUT, ConstValue, FieldDecl, HumanInputNode
from app.agent.dsl.nodes.human_input import HUMAN_INPUT_ACTION_OUTPUT, HumanInputField
from app.runtime.engine.context import (
    NodeContext,
    NodeOutcome,
    PlannedNode,
    Resolution,
    ResumeInput,
    failed,
)
from app.runtime.engine.events import PendingForm, PendingFormAction
from app.runtime.engine.plan import node_of
from app.runtime.engine.pool import value_matches
from app.runtime.enums import RunErrorCode

__all__ = ["DEFAULTS_KEY", "ITEM_ID_KEY", "HumanInputExecutor"]

# resume_data 的键
ITEM_ID_KEY = "item_id"
DEFAULTS_KEY = "defaults"
UNKNOWN_ACTION_MESSAGE = "提交的按钮不在表单里"


class HumanInputExecutor:
    async def run(self, node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        config = node_of(node, HumanInputNode).config
        fields = [item for item in config.fields if item.name]
        defaults = {item.name: _default(item, ctx) for item in fields}
        form = PendingForm(
            title=config.title,
            content=ctx.render(config.content),
            fields=[_declared(item, defaults[item.name]) for item in fields],
            actions=[
                PendingFormAction(id=action.id, label=action.label, style=action.style)
                for action in config.actions
            ],
        )
        item = ctx.pending_input(form, config.timeout_minutes)
        return NodeOutcome(
            status="paused",
            pending=(item,),
            resume_data={ITEM_ID_KEY: item.item_id, DEFAULTS_KEY: defaults},
        )

    async def resume(
        self, node: PlannedNode, ctx: NodeContext, resumed: ResumeInput
    ) -> NodeOutcome:
        config = node_of(node, HumanInputNode).config
        resolution = _resolution(resumed)
        stored = resumed.data.get(DEFAULTS_KEY)
        defaults: Mapping[str, Any] = stored if isinstance(stored, Mapping) else {}
        names = [item.name for item in config.fields if item.name]
        if resolution.timed_out:
            outputs = {name: defaults.get(name) for name in names}
            outputs[HUMAN_INPUT_ACTION_OUTPUT] = HANDLE_TIMEOUT
            return NodeOutcome(status="succeeded", outputs=outputs, handles=(HANDLE_TIMEOUT,))
        action = resolution.action_id
        if action is None or action not in {item.id for item in config.actions}:
            return failed(RunErrorCode.INTERNAL_ERROR, UNKNOWN_ACTION_MESSAGE)
        values = resolution.values
        outputs = {name: values[name] if name in values else defaults.get(name) for name in names}
        outputs[HUMAN_INPUT_ACTION_OUTPUT] = action
        return NodeOutcome(status="succeeded", outputs=outputs, handles=(action,))


def _default(item: HumanInputField, ctx: NodeContext) -> Any:
    """字段的默认值此刻取值；引用的值是 null、或者类型和字段对不上，当作没有默认值。"""
    if item.default is None:
        return None
    value = ctx.resolve(item.default)
    return value if value_matches(value, item.type) else None


def _declared(item: HumanInputField, default: Any) -> FieldDecl:
    return FieldDecl(
        name=item.name,
        type=item.type,
        label=item.label,
        description=item.description,
        required=item.required,
        default=None if default is None else ConstValue(value=default),
        options=list(item.options),
        max_length=item.max_length,
    )


def _resolution(resumed: ResumeInput) -> Resolution:
    if len(resumed.resolutions) != 1:
        raise RuntimeError("人工输入节点恢复时应当正好有一项处理结果")
    resolution = resumed.resolutions[0]
    if resolution.item_id != resumed.data.get(ITEM_ID_KEY):
        raise RuntimeError("人工输入节点恢复时拿到的处理结果不是它的待处理项")
    return resolution
