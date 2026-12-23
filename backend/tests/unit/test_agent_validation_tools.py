"""工具绑定的校验（docs/design/agent-v1.md 第 3.2、3.3、13.3 节；toolhub-v1.md 第 8.1–8.3 节）。

取值（保存草稿时，不查库）：工具节点的 binding_id、operation 必填；智能体节点的 tool_binding_ids
每项必填、不能重复。

资源（ToolhubCheck，toolhub 用替身）：

- 图里没有工具节点、HTTP 请求节点，智能体节点也没绑工具时，一次都不调 toolhub；
- 用到时 describe_bindings、check_bindings 各一次批量调用；智能体节点按绑定整体查，工具节点查
  选的操作；同一个检查器里描述只取一次；
- 问题码按名字对到 IssueCode：智能体节点的报在 /config/tool_binding_ids/{i}，工具节点绑定一级的
  在 /config/binding_id、操作一级的在 /config/operation；没有约定的码按 TOOL_NOT_USABLE 报；
- 保存草稿时不报使用权；按谁的权限查的人不在了时不调 check_bindings；
- 工具节点按操作的定义查参数、超时和输出字段；智能体节点暴露给模型的函数不超过 64 个。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.agent.dsl import Graph, LimitBounds
from app.agent.enums import AgentKind
from app.agent.validation import Issue, validate_draft
from app.agent.validation.resources import ResourceChecker
from app.agent.validation.tool_resources import ToolhubCheck, ToolhubUnavailableError
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.model_hub.domain import ModelCapability
from app.toolhub.service import (
    BindingIssue,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    SkillDescriptor,
    ToolCallContext,
    ToolCallResult,
)
from tests.helpers.agent_app import CHAT_MODEL, install_fake_targets
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.unit

BOUNDS = LimitBounds.model_validate(
    {
        "max_node_executions": {"default": 100, "max": 200},
        "timeout_seconds": {"default": 300, "max": 600},
        "max_run_tokens": {"default": 200000, "max": 400000},
    }
)
AGENT_ID = "agt_1"
USER = Principal(
    user_id="u_editor", username="editor", display_name="编辑", permissions=frozenset()
)
NO_SESSION: Any = object()
TIMEOUT_MS = 30000
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}
Ref = tuple[str, str | None]


@dataclass
class Toolhub:
    """toolhub 替身：describe 按 bindings 给出操作，check_bindings 按 (绑定, 操作) 给问题码。

    每次调用都记下来：described 是每次要描述的绑定，checked 是每次查的 (agent_id, refs, 谁)。
    """

    bindings: dict[str, tuple[OperationDescriptor, ...]] = field(default_factory=dict)
    codes: dict[Ref, str] = field(default_factory=dict)
    described: list[list[str]] = field(default_factory=list)
    checked: list[tuple[str, list[Ref], str]] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        assert agent_id == AGENT_ID
        self.described.append(list(binding_ids))
        return {key: self.bindings[key] for key in binding_ids if key in self.bindings}

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        return {}

    async def check_bindings(
        self, agent_id: str, refs: Sequence[Ref], principal: Principal
    ) -> list[BindingIssue]:
        self.checked.append((agent_id, list(refs), principal.user_id))
        return [BindingIssue(b, o, self.codes[(b, o)]) for b, o in refs if (b, o) in self.codes]

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        return None

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("校验不调用工具")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("校验不发请求")


def op(
    binding_id: str,
    name: str,
    *,
    input_schema: Mapping[str, Any] | None = None,
    output_schema: Mapping[str, Any] | None = None,
    timeout_ms: int = TIMEOUT_MS,
) -> OperationDescriptor:
    return OperationDescriptor(
        binding_id=binding_id,
        operation=name,
        function_name=f"{binding_id}__{name}",
        title=name,
        description="",
        input_schema=input_schema or {"type": "object", "properties": {}},
        output_schema=output_schema,
        side_effect=False,
        requires_confirmation=False,
        timeout_ms=timeout_ms,
    )


def tool(
    node_id: str = "tool", binding_id: str = "b_search", operation: str = "search", **config: Any
) -> dict[str, Any]:
    config = {"binding_id": binding_id, "operation": operation, **config}
    return {"id": node_id, "type": "tool", "config": config}


def agent(*binding_ids: str) -> dict[str, Any]:
    config = {
        "model": {"model_or_route": CHAT_MODEL},
        "query": "{{#start.query#}}",
        "tool_binding_ids": list(binding_ids),
    }
    return {"id": "agent", "type": "agent", "config": config}


def chain(*nodes: dict[str, Any]) -> Graph:
    """start → nodes… → answer，每个节点都从 out 出口连到下一个。"""
    ordered = [START, *nodes, ANSWER]
    edges = [
        {"source": a["id"], "source_handle": "out", "target": b["id"]}
        for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


async def check(
    toolhub: Toolhub | None,
    graph: Graph,
    *,
    with_permissions: bool = True,
    principal: Principal | None = USER,
) -> list[Issue]:
    tools = ToolhubCheck(toolhub, agent_id=AGENT_ID, principal=principal)
    return await tools.check(graph, AgentKind.CHAT, with_permissions=with_permissions)


def view(issues: list[Issue]) -> list[tuple[str, str | None, str | None, dict[str, Any]]]:
    return [(item.code.value, item.node_id, item.path, dict(item.params)) for item in issues]


class NoResources:
    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


SEARCH = {"binding_id": "b_search", "operation": "search"}


# ---------------------------------------------------------------- 取值


async def test_values_need_bindings_and_operations() -> None:
    graph = chain(agent("", "b_mail", "b_mail"), tool(binding_id="", operation=" "))
    issues = await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())
    assert [(item.code.value, item.node_id, item.path) for item in issues] == [
        ("FIELD_REQUIRED", "agent", "/config/tool_binding_ids/0"),
        ("FIELD_INVALID", "agent", "/config/tool_binding_ids/2"),
        ("FIELD_REQUIRED", "tool", "/config/binding_id"),
        ("FIELD_REQUIRED", "tool", "/config/operation"),
    ]


# ---------------------------------------------------------------- 调用次数


async def test_graphs_without_tools_never_ask_toolhub() -> None:
    toolhub = Toolhub()
    graph = chain(agent(), tool(binding_id="", operation=""))
    assert await check(toolhub, graph) == []
    assert (toolhub.described, toolhub.checked) == ([], [])
    # 没装配 toolhub 也没关系：用不到
    assert await check(None, graph) == []


async def test_one_describe_and_one_check_per_validation() -> None:
    toolhub = Toolhub(
        bindings={
            "b_search": (op("b_search", "search"), op("b_search", "suggest")),
            "b_mail": (op("b_mail", "send"),),
        }
    )
    graph = chain(
        agent("b_search", "b_mail"),
        tool("t1"),
        tool("t2", "b_mail", "send"),
        tool("t3"),
    )
    tools = ToolhubCheck(toolhub, agent_id=AGENT_ID, principal=USER)
    assert await tools.check(graph, AgentKind.CHAT, with_permissions=True) == []
    refs = [("b_search", None), ("b_mail", None), ("b_search", "search"), ("b_mail", "send")]
    assert toolhub.checked == [(AGENT_ID, refs, USER.user_id)]
    assert toolhub.described == [["b_search", "b_mail"]]
    # 编快照时用校验时取过的描述
    await tools.snapshot_bindings(graph)
    assert toolhub.described == [["b_search", "b_mail"]]


@pytest.mark.parametrize("agent_id", [AGENT_ID, None])
async def test_tools_without_toolhub_or_agent_are_a_wiring_error(agent_id: str | None) -> None:
    toolhub = None if agent_id else Toolhub()
    tools = ToolhubCheck(toolhub, agent_id=agent_id, principal=USER)
    with pytest.raises(ToolhubUnavailableError):
        await tools.check(chain(tool()), AgentKind.CHAT, with_permissions=False)


# ---------------------------------------------------------------- 问题码和位置


@pytest.mark.parametrize(
    ("code", "path"),
    [
        ("TOOL_BINDING_NOT_FOUND", "/config/binding_id"),
        ("TOOL_REVOKED", "/config/binding_id"),
        ("TOOL_NOT_USABLE", "/config/binding_id"),
        ("CREDENTIAL_NOT_FOUND", "/config/binding_id"),
        ("TOOL_OPERATION_NOT_FOUND", "/config/operation"),
        ("TOOL_OPERATION_REMOVED", "/config/operation"),
        ("TOOL_OPERATION_PENDING_REVIEW", "/config/operation"),
        # 绑定还有能调用的操作：停用的只是这项操作
        ("TOOL_DISABLED", "/config/operation"),
    ],
)
async def test_tool_node_codes(code: str, path: str) -> None:
    toolhub = Toolhub(
        bindings={"b_search": (op("b_search", "suggest"),)}, codes={("b_search", "search"): code}
    )
    assert view(await check(toolhub, chain(tool()))) == [(code, "tool", path, SEARCH)]


async def test_disabled_tool_lands_on_the_binding() -> None:
    # 整个工具停用时 describe 不给它的操作
    toolhub = Toolhub(codes={("b_search", "search"): "TOOL_DISABLED"})
    assert view(await check(toolhub, chain(tool()))) == [
        ("TOOL_DISABLED", "tool", "/config/binding_id", SEARCH)
    ]


async def test_agent_node_codes_point_at_the_binding_entry() -> None:
    toolhub = Toolhub(
        bindings={"b_ok": (op("b_ok", "a"),)},
        codes={("b_gone", None): "TOOL_BINDING_NOT_FOUND", ("b_odd", None): "SOMETHING_NEW"},
    )
    graph = chain(agent("b_ok", "b_gone", "b_gone", "b_odd"))
    assert view(await check(toolhub, graph)) == [
        (
            "TOOL_BINDING_NOT_FOUND",
            "agent",
            "/config/tool_binding_ids/1",
            {"binding_id": "b_gone", "operation": ""},
        ),
        # 没有约定的码按没有使用权报：宁可拦下
        (
            "TOOL_NOT_USABLE",
            "agent",
            "/config/tool_binding_ids/3",
            {"binding_id": "b_odd", "operation": ""},
        ),
    ]


# ---------------------------------------------------------------- 草稿、人不在了


REQUIRED_CITY = {
    "type": "object",
    "properties": {"city": {"type": "string"}},
    "required": ["city"],
}


async def test_draft_save_does_not_report_use_permission() -> None:
    toolhub = Toolhub(
        bindings={"b_search": (op("b_search", "search", input_schema=REQUIRED_CITY),)},
        codes={
            ("b_search", "search"): "TOOL_NOT_USABLE",
            ("b_other", "x"): "TOOL_NOT_USABLE",
            ("b_mail", None): "TOOL_NOT_USABLE",
        },
    )
    graph = chain(agent("b_mail"), tool(), tool("t2", "b_other", "x"))
    # toolhub 没往下查的引用只查定义；描述里没有的操作也不报不存在
    missing = {"argument": "city"}
    assert view(await check(toolhub, graph, with_permissions=False)) == [
        ("TOOL_ARGUMENT_MISSING", "tool", "/config/arguments/city", missing)
    ]
    assert [item.code.value for item in await check(toolhub, graph)] == ["TOOL_NOT_USABLE"] * 3


async def test_without_the_principal_nothing_is_usable() -> None:
    toolhub = Toolhub(bindings={"b_search": (op("b_search", "search"),)})
    graph = chain(tool(), tool("t2", "b_gone", "x"))
    published = await check(toolhub, graph, principal=None)
    gone = {"binding_id": "b_gone", "operation": "x"}
    assert view(published) == [
        ("TOOL_NOT_USABLE", "tool", "/config/binding_id", SEARCH),
        ("TOOL_BINDING_NOT_FOUND", "t2", "/config/binding_id", gone),
    ]
    draft = await check(toolhub, graph, principal=None, with_permissions=False)
    assert view(draft) == [("TOOL_BINDING_NOT_FOUND", "t2", "/config/binding_id", gone)]
    assert toolhub.checked == []


# ---------------------------------------------------------------- 工具节点的定义


async def test_required_arguments() -> None:
    schema = {
        "type": "object",
        "properties": {
            "city": {"type": "string"},
            "days": {"type": "integer"},
            "note": {"type": ["string", "null"]},
        },
        "required": ["city", "days", "note"],
    }
    toolhub = Toolhub(bindings={"b_search": (op("b_search", "search", input_schema=schema),)})
    arguments = {"days": {"value": None}, "note": {"value": None}}
    assert view(await check(toolhub, chain(tool(arguments=arguments)))) == [
        ("TOOL_ARGUMENT_MISSING", "tool", "/config/arguments/city", {"argument": "city"}),
        ("TOOL_ARGUMENT_MISSING", "tool", "/config/arguments/days", {"argument": "days"}),
    ]


async def test_argument_types() -> None:
    schema = {
        "type": "object",
        "properties": {
            "city": {"type": "string"},
            "days": {"type": "integer"},
            "weeks": {"type": "integer"},
            "ratio": {"type": "number"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "ids": {"type": "array", "items": {"type": "integer"}},
            "flag": {"type": "boolean"},
            "meta": {"type": "object"},
            "anything": {},
        },
    }
    toolhub = Toolhub(bindings={"b_search": (op("b_search", "search", input_schema=schema),)})
    arguments = {
        "city": {"ref": ["start", "query"]},
        "days": {"value": 2.5},
        "weeks": {"value": 3.0},
        "ratio": {"value": "high"},
        "tags": {"ref": ["sys", "department_names"]},
        "ids": {"value": [1, 2.5]},
        "flag": {"ref": ["start", "query"]},
        "meta": {"value": {"a": 1}},
        "anything": {"value": [1, "x"]},
    }
    mismatch = {"ref": "start.query", "expected": "boolean", "actual": "string"}
    assert view(await check(toolhub, chain(tool(arguments=arguments)))) == [
        ("FIELD_INVALID", "tool", "/config/arguments/days", {}),
        ("FIELD_INVALID", "tool", "/config/arguments/ratio", {}),
        ("FIELD_INVALID", "tool", "/config/arguments/ids", {}),
        ("REF_TYPE_MISMATCH", "tool", "/config/arguments/flag", mismatch),
    ]


async def test_extra_arguments_only_when_the_schema_is_closed() -> None:
    closed = {**REQUIRED_CITY, "additionalProperties": False}
    toolhub = Toolhub(
        bindings={
            "b_search": (op("b_search", "search", input_schema=closed),),
            "b_open": (op("b_open", "search", input_schema=REQUIRED_CITY),),
        }
    )
    arguments = {"city": {"value": "杭州"}, "a/b": {"value": 1}}
    graph = chain(tool(arguments=arguments), tool("t2", "b_open", arguments=arguments))
    assert view(await check(toolhub, graph)) == [
        ("FIELD_INVALID", "tool", "/config/arguments/a~1b", {})
    ]


@pytest.mark.parametrize(("timeout_ms", "invalid"), [(25000, True), (20000, False), (None, False)])
async def test_timeout_within_the_operation_limit(timeout_ms: int | None, invalid: bool) -> None:
    toolhub = Toolhub(bindings={"b_search": (op("b_search", "search", timeout_ms=20000),)})
    found = view(await check(toolhub, chain(tool(timeout_ms=timeout_ms))))
    assert found == ([("FIELD_INVALID", "tool", "/config/timeout_ms", {})] if invalid else [])


async def test_output_fields_follow_the_current_schema() -> None:
    schema = {
        "type": "object",
        "properties": {"temperature": {"type": "number"}, "summaryText": {"type": "string"}},
    }
    toolhub = Toolhub(
        bindings={
            "b_search": (op("b_search", "search", output_schema=schema),),
            "b_plain": (op("b_plain", "search"),),
        }
    )
    fresh = [
        {"name": "temperature", "key": "temperature", "type": "number"},
        {"name": "summary_text", "key": "summaryText", "type": "string"},
    ]
    graph = chain(
        tool("fresh", output_fields=fresh),
        tool("stale", output_fields=fresh[:1]),
        tool("plain", "b_plain"),
        tool("plain_stale", "b_plain", output_fields=fresh[:1]),
    )
    assert [(item.code.value, item.node_id, item.path) for item in await check(toolhub, graph)] == [
        ("TOOL_OUTPUTS_CHANGED", "stale", "/config/output_fields"),
        ("TOOL_OUTPUTS_CHANGED", "plain_stale", "/config/output_fields"),
    ]


async def test_operation_missing_from_the_description() -> None:
    # 两次调用之间操作被去掉了：toolhub 没报问题，描述里却没有
    toolhub = Toolhub(bindings={"b_search": (op("b_search", "suggest"),)})
    assert view(await check(toolhub, chain(tool()))) == [
        ("TOOL_OPERATION_NOT_FOUND", "tool", "/config/operation", SEARCH)
    ]


async def test_toolhub_issues_come_before_definitions() -> None:
    toolhub = Toolhub(
        bindings={"b_search": (op("b_search", "search", input_schema=REQUIRED_CITY),)},
        codes={("b_search", "search"): "TOOL_OPERATION_PENDING_REVIEW"},
    )
    assert view(await check(toolhub, chain(tool()))) == [
        ("TOOL_OPERATION_PENDING_REVIEW", "tool", "/config/operation", SEARCH)
    ]


# ---------------------------------------------------------------- 智能体节点的函数数


@pytest.mark.parametrize(("second", "too_many"), [(24, False), (25, True)])
async def test_agent_functions_limit(second: int, too_many: bool) -> None:
    toolhub = Toolhub(
        bindings={
            "b1": tuple(op("b1", f"op_{index}") for index in range(40)),
            "b2": tuple(op("b2", f"op_{index}") for index in range(second)),
        }
    )
    # 重复的绑定只算一次（取值校验另报重复）
    found = view(await check(toolhub, chain(agent("b1", "b2", "b1"))))
    params = {"max": 64, "count": 40 + second}
    expected = [("TOOL_FUNCTIONS_TOO_MANY", "agent", "/config/tool_binding_ids", params)]
    assert found == (expected if too_many else [])


# ---------------------------------------------------------------- 和模型的检查合在一起


async def test_resource_checker_merges_tool_issues_by_node(monkeypatch: pytest.MonkeyPatch) -> None:
    targets = install_fake_targets(monkeypatch)
    targets.add(CHAT_MODEL)
    toolhub = Toolhub(codes={("b_gone", None): "TOOL_BINDING_NOT_FOUND"})
    checker = ResourceChecker(
        NO_SESSION,
        principal=USER,
        grants=InMemoryIamStore(),
        resources=BoundResources({}),
        toolhub=toolhub,
        agent_id=AGENT_ID,
    )
    graph = chain(agent("b_gone"), tool("t1", "b_gone", "x"))
    toolhub.codes[("b_gone", "x")] = "TOOL_BINDING_NOT_FOUND"
    issues = await checker.check(graph, kind=AgentKind.CHAT, with_permissions=False)
    assert [(item.code.value, item.node_id, item.path) for item in issues] == [
        ("MODEL_CAPABILITY_MISSING", "agent", "/config/model/model_or_route"),
        ("TOOL_BINDING_NOT_FOUND", "agent", "/config/tool_binding_ids/0"),
        ("TOOL_BINDING_NOT_FOUND", "t1", "/config/binding_id"),
    ]
    assert issues[0].params["capability"] == ModelCapability.TOOL_CALL.value
