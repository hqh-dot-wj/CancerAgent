"""人工输入节点的校验（docs/design/agent-v1.md 第 3.3、13.1、26 节），保存草稿时的结果。

- 按钮的 id 就是出口名：保留名、重复在结构校验第 1 步报，后面几步不再往下查；
- 至少一个按钮、按钮的文字必填，在第 7 步报；没有按钮时 timeout 出口照样能连出去；
- 字段：名字必填、格式、不能叫 action、不能重复；类型限 string、number、boolean、
  array[string]；常量默认值要符合类型，引用的默认值由引用校验按字段的类型查；
- 内容模板里的引用同其他模板；
- 不能放进容器（M2.4）：报 CONTAINER_NODE_FORBIDDEN，参数 node_type；
- 对话型、任务型都能用；timeout 出口没连时给 warning。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, LimitBounds
from app.agent.enums import AgentKind
from app.agent.validation import Issue, validate_draft

pytestmark = pytest.mark.unit

BOUNDS = LimitBounds.model_validate(
    {
        "max_node_executions": {"default": 100, "max": 200},
        "timeout_seconds": {"default": 300, "max": 600},
        "max_run_tokens": {"default": 200000, "max": 400000},
    }
)
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}
END = {
    "id": "end",
    "type": "end",
    "config": {"outputs": [{"name": "action", "value": {"ref": ["form", "action"]}}]},
}
OK = {"id": "ok", "label": "好"}
Link = tuple[str, str, str]


class NoResources:
    """资源校验当作没有问题：这里只看结构和引用。"""

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


def make(nodes: list[dict[str, Any]], links: list[Link], kind: str = "chat") -> Graph:
    edges = [{"source": s, "source_handle": h, "target": t} for s, h, t in links]
    return Graph.model_validate({"dsl_version": 1, "kind": kind, "nodes": nodes, "edges": edges})


def form(**config: Any) -> dict[str, Any]:
    return {"id": "form", "type": "human_input", "config": config}


def form_graph(*, kind: str = "chat", **config: Any) -> Graph:
    """start → form，form 的每个按钮和 timeout 都连到回复（任务型连到结束）。"""
    terminal = ANSWER if kind == "chat" else END
    config.setdefault("actions", [OK])
    handles = dict.fromkeys([*(item["id"] for item in config["actions"]), "timeout"])
    links = [("start", "out", "form"), *(("form", handle, terminal["id"]) for handle in handles)]
    return make([START, form(**config), terminal], links, kind)


async def issues_of(graph: Graph) -> list[Issue]:
    return await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())


async def found(graph: Graph) -> list[tuple[str, str | None, dict[str, Any]]]:
    return [(item.code.value, item.path, dict(item.params)) for item in await issues_of(graph)]


@pytest.mark.parametrize("kind", ["chat", "task"])
async def test_a_complete_form_has_no_issues(kind: str) -> None:
    graph = form_graph(
        kind=kind,
        title="审批",
        content="请审核：{{#sys.user_name#}}",
        fields=[
            {"name": "comment", "type": "string", "options": ["同意", "再议"]},
            {"name": "amount", "type": "number", "default": {"value": 1.5}},
            {"name": "urgent", "type": "boolean", "default": {"value": False}},
            {"name": "tags", "type": "array[string]", "default": {"value": ["a", "b"]}},
            {"name": "who", "type": "string", "default": {"ref": ["sys", "user_name"]}},
        ],
        actions=[{"id": "approve", "label": "通过"}, {"id": "reject", "label": "驳回"}],
    )
    assert await issues_of(graph) == []


async def test_buttons_are_required_and_timeout_still_leads_on() -> None:
    assert await found(form_graph(actions=[])) == [("FIELD_REQUIRED", "/config/actions", {})]


async def test_button_ids_are_outlet_names() -> None:
    actions = [
        {"id": "timeout", "label": "超时"},
        {"id": "ok", "label": ""},
        {"id": "ok", "label": "再来"},
        {"id": "error", "label": "出错"},
    ]
    # 第 1 步就有 error：第二个按钮没写文字（第 7 步）这时还不报
    assert await found(form_graph(actions=actions)) == [
        ("HANDLE_RESERVED", "/config/actions/0/id", {"name": "timeout"}),
        ("NAME_DUPLICATE", "/config/actions/2/id", {"name": "ok"}),
        ("HANDLE_RESERVED", "/config/actions/3/id", {"name": "error"}),
    ]


async def test_button_labels_are_required() -> None:
    actions = [{"id": "ok", "label": " "}, {"id": "no", "label": "否"}]
    assert await found(form_graph(actions=actions)) == [
        ("FIELD_REQUIRED", "/config/actions/0/label", {})
    ]


async def test_field_names() -> None:
    fields = [{"name": ""}, {"name": "1st"}, {"name": "action"}, {"name": "note"}, {"name": "note"}]
    assert await found(form_graph(fields=fields)) == [
        ("FIELD_REQUIRED", "/config/fields/0/name", {}),
        ("FIELD_INVALID", "/config/fields/1/name", {}),
        ("HANDLE_RESERVED", "/config/fields/2/name", {"name": "action"}),
        ("NAME_DUPLICATE", "/config/fields/4/name", {"name": "note"}),
    ]


@pytest.mark.parametrize(
    "var_type",
    ["object", "file", "array[number]", "array[boolean]", "array[object]", "array[file]"],
)
async def test_other_field_types_are_rejected(var_type: str) -> None:
    fields = [{"name": "x", "type": var_type}]
    assert await found(form_graph(fields=fields)) == [
        ("FIELD_INVALID", "/config/fields/0/type", {})
    ]


@pytest.mark.parametrize(
    ("field", "where"),
    [
        ({"type": "string", "default": {"value": 3}}, "default"),
        ({"type": "number", "default": {"value": "3"}}, "default"),
        ({"type": "boolean", "default": {"value": "true"}}, "default"),
        ({"type": "array[string]", "default": {"value": ["a", 1]}}, "default"),
        ({"type": "string", "options": ["甲", "乙"], "default": {"value": "丙"}}, "default"),
        ({"type": "string", "max_length": 2, "default": {"value": "太长了"}}, "default"),
        ({"type": "number", "options": ["1"]}, "options"),
        ({"type": "boolean", "max_length": 3}, "max_length"),
    ],
)
async def test_constant_defaults_fit_the_field(field: dict[str, Any], where: str) -> None:
    graph = form_graph(fields=[{"name": "x", **field}])
    assert await found(graph) == [("FIELD_INVALID", f"/config/fields/0/{where}", {})]


async def test_reference_defaults_are_checked_by_the_field_type() -> None:
    fields = [
        {"name": "depts", "type": "array[string]", "default": {"ref": ["sys", "department_names"]}},
        {"name": "count", "type": "number", "default": {"ref": ["sys", "user_id"]}},
        {"name": "ghost", "type": "string", "default": {"ref": ["nobody", "x"]}},
    ]
    mismatch = {"ref": "sys.user_id", "expected": "number", "actual": "string"}
    assert await found(form_graph(fields=fields)) == [
        ("REF_TYPE_MISMATCH", "/config/fields/1/default", mismatch),
        ("REF_NOT_FOUND", "/config/fields/2/default", {"ref": "nobody.x"}),
    ]


async def test_content_follows_the_template_rules() -> None:
    graph = form_graph(content="附件：{{#start.files#}}，来自 {{#nobody.x#}}")
    assert await found(graph) == [
        ("REF_TYPE_MISMATCH", "/config/content", {"ref": "start.files"}),
        ("REF_NOT_FOUND", "/config/content", {"ref": "nobody.x"}),
    ]


async def test_cannot_be_put_in_a_container() -> None:
    """容器里的节点不能暂停：放进循环报 CONTAINER_NODE_FORBIDDEN，落在表单上。"""
    loop = {"id": "loop_1", "type": "loop"}
    graph = make(
        [START, loop, {**form(actions=[OK]), "parent_id": "loop_1"}, ANSWER],
        [
            ("start", "out", "loop_1"),
            ("loop_1", "body", "form"),
            ("loop_1", "out", "answer"),
        ],
    )
    issues = await issues_of(graph)
    assert [(item.code.value, item.node_id, item.path, item.params) for item in issues] == [
        ("CONTAINER_NODE_FORBIDDEN", "form", "/parent_id", {"node_type": "human_input"})
    ]


async def test_unconnected_timeout_is_only_a_warning() -> None:
    graph = make(
        [START, form(actions=[OK]), ANSWER], [("start", "out", "form"), ("form", "ok", "answer")]
    )
    issues = await issues_of(graph)
    assert [(item.code.value, item.level.value, item.params) for item in issues] == [
        ("OUTLET_UNCONNECTED", "warning", {"handle": "timeout"})
    ]
