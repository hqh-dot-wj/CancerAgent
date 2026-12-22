"""人工输入节点的执行器（docs/design/agent-v1.md 第 3.3、5.3、14.7 节）。

- run：content 按模板渲染；默认值此刻取值，引用的值为 null 或类型对不上时当作没有默认值；
  名字还空着的字段不进表单；返回 paused 和一项待处理项，截止时间按 timeout_minutes；
- resume：提交了就输出提交的值（没填的取默认值），action 是按钮 id，走按钮的出口；超时输出默认值，
  action 是 timeout，走 timeout 出口；
- 交回来的处理结果对不上这一项时抛 RuntimeError（引擎的错）；按钮不在配置里按内部错误失败。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from app.agent.dsl import HumanInputNode
from app.agent.dsl.types import VarType
from app.runtime.engine.context import PlannedNode, Resolution, ResumeInput
from app.runtime.engine.events import HumanInputItem
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.human_input import DEFAULTS_KEY, ITEM_ID_KEY, HumanInputExecutor
from tests.helpers.runtime_fakes import FAKE_NOW, FakeNodeContext, planned

pytestmark = pytest.mark.unit

ITEM_ID = "item_hi"


def _node(**config: Any) -> PlannedNode:
    base: dict[str, Any] = {
        "title": "审批",
        "content": "请审批：{{#start.topic#}}",
        "fields": [
            {"name": "comment", "type": "string", "label": "意见", "default": {"value": "同意"}},
            {"name": "owner", "type": "string", "default": {"ref": ["start", "owner"]}},
            {"name": "score", "type": "number", "required": True},
            {"name": "", "type": "string"},  # 名字还空着
        ],
        "actions": [
            {"id": "approve", "label": "通过", "style": "primary"},
            {"id": "reject", "label": "驳回"},
        ],
        "timeout_minutes": 90,
    }
    base.update(config)
    node = HumanInputNode.model_validate({"id": "hi", "type": "human_input", "config": base})
    return planned(node)


def _ctx(**values: Any) -> FakeNodeContext:
    ctx = FakeNodeContext(node_id="hi")
    ctx.set("start", "topic", "差旅报销")
    for name, value in values.items():
        ctx.set("start", name, value)
    return ctx


def _resumed(defaults: dict[str, Any], *resolutions: Resolution) -> ResumeInput:
    return ResumeInput(data={ITEM_ID_KEY: ITEM_ID, DEFAULTS_KEY: defaults}, resolutions=resolutions)


async def test_run_pauses_with_a_rendered_form() -> None:
    outcome = await HumanInputExecutor().run(_node(), _ctx(owner="张三"))

    assert outcome.status == "paused"
    (item,) = outcome.pending
    assert isinstance(item, HumanInputItem)
    assert (item.item_id, item.node_id) == (ITEM_ID, "hi")
    assert item.deadline_at == FAKE_NOW + timedelta(minutes=90)
    form = item.form
    assert (form.title, form.content) == ("审批", "请审批：差旅报销")
    assert [field.name for field in form.fields] == ["comment", "owner", "score"]
    defaults = [None if field.default is None else field.default.value for field in form.fields]
    assert defaults == ["同意", "张三", None]
    assert form.fields[2].required
    assert form.fields[2].type == VarType.NUMBER
    assert [(action.id, action.style) for action in form.actions] == [
        ("approve", "primary"),
        ("reject", "default"),
    ]
    assert outcome.resume_data == {
        ITEM_ID_KEY: ITEM_ID,
        DEFAULTS_KEY: {"comment": "同意", "owner": "张三", "score": None},
    }


@pytest.mark.parametrize("owner", [None, 42])
async def test_defaults_that_do_not_fit_the_field_are_dropped(owner: Any) -> None:
    outcome = await HumanInputExecutor().run(_node(), _ctx(owner=owner))
    (item,) = outcome.pending
    assert isinstance(item, HumanInputItem)
    assert item.form.fields[1].default is None
    assert outcome.resume_data is not None
    assert outcome.resume_data[DEFAULTS_KEY]["owner"] is None


async def test_resume_outputs_the_submitted_values_and_takes_the_button() -> None:
    defaults = {"comment": "同意", "owner": "张三", "score": None}
    submitted = Resolution(
        item_id=ITEM_ID, action_id="reject", values={"score": 2, "owner": "李四"}
    )
    outcome = await HumanInputExecutor().resume(_node(), _ctx(), _resumed(defaults, submitted))

    assert outcome.status == "succeeded"
    assert outcome.handles == ("reject",)
    assert dict(outcome.outputs) == {
        "comment": "同意",
        "owner": "李四",
        "score": 2,
        "action": "reject",
    }


async def test_timeout_outputs_the_defaults_and_takes_the_timeout_exit() -> None:
    defaults = {"comment": "同意", "owner": None, "score": None}
    expired = Resolution(item_id=ITEM_ID, action_id="timeout", timed_out=True)
    outcome = await HumanInputExecutor().resume(_node(), _ctx(), _resumed(defaults, expired))

    assert outcome.status == "succeeded"
    assert outcome.handles == ("timeout",)
    assert dict(outcome.outputs) == {
        "comment": "同意",
        "owner": None,
        "score": None,
        "action": "timeout",
    }


async def test_unknown_button_fails_the_node() -> None:
    submitted = Resolution(item_id=ITEM_ID, action_id="escalate", values={})
    outcome = await HumanInputExecutor().resume(_node(), _ctx(), _resumed({}, submitted))
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.INTERNAL_ERROR


@pytest.mark.parametrize(
    "resolutions",
    [
        (),
        (Resolution(item_id="item_other", action_id="approve"),),
        (
            Resolution(item_id=ITEM_ID, action_id="approve"),
            Resolution(item_id=ITEM_ID, action_id="reject"),
        ),
    ],
)
async def test_mismatched_resolutions_are_an_engine_error(
    resolutions: tuple[Resolution, ...],
) -> None:
    with pytest.raises(RuntimeError):
        await HumanInputExecutor().resume(_node(), _ctx(), _resumed({}, *resolutions))
