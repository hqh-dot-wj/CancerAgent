"""技能的校验（docs/design/store-v1.md 10.2、10.3、11.2）。

- 取值见共用样例 chat-skill-values；这里补智能体工具的保留名和结构化输出的字段；
- 绑定：该选技能的地方选了别的工具报 SKILL_BINDING_INVALID，反过来报 FIELD_INVALID；绑定不存在、
  停用、没有使用权照工具的规则；没有脚本的技能也能用；同一个节点里技能不能重名；
- 函数数：带了技能多三个函数；容器里带了要确认的脚本报 CONTAINER_PAUSE_UNSUPPORTED；
- 模型：带技能要会调工具，技能节点设了结构化输出还要会输出 JSON；
- 快照：记下技能的脚本和要不要确认；运行时按绑定整体复查，升级后没了的脚本不算问题。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.agent.dsl import Graph, LimitBounds, Snapshot
from app.agent.enums import AgentKind
from app.agent.validation import Issue, validate_draft
from app.agent.validation.call_sites import agent_tool_issues
from app.agent.validation.pausing import snapshot_pauses
from app.agent.validation.resources import ResourceChecker
from app.agent.validation.tool_resources import ToolhubCheck
from app.agent.versions import compile_snapshot
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.model_hub.domain import ModelCapability
from app.toolhub.service import SKILL_FUNCTION_NAMES, BindingIssue
from tests.helpers.agent_app import CHAT_MODEL, install_fake_targets
from tests.helpers.iam_memory_store import InMemoryIamStore
from tests.helpers.toolhub_fakes import FakeToolhub, operation, skill, skill_script

pytestmark = pytest.mark.unit

AGENT_ID = "agt_1"
USER = Principal(
    user_id="u_editor", username="editor", display_name="编辑", permissions=frozenset()
)
NO_SESSION: Any = object()
BOUNDS = LimitBounds.model_validate(
    {
        "max_node_executions": {"default": 100, "max": 200},
        "timeout_seconds": {"default": 300, "max": 600},
        "max_run_tokens": {"default": 200000, "max": 400000},
    }
)
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}
MODEL = {"model_or_route": CHAT_MODEL}
SKILL_IDS = "/config/skill_binding_ids"


def agent(*skills: str, node_id: str = "agent", **config: Any) -> dict[str, Any]:
    base = {
        "harness": "agent-loop/2",
        "model": MODEL,
        "query": "{{#start.query#}}",
        "skill_binding_ids": list(skills),
    }
    return {"id": node_id, "type": "agent", "config": {**base, **config}}


def skill_node(binding_id: str = "b_pdf", node_id: str = "s1", **config: Any) -> dict[str, Any]:
    base = {"skill_binding_id": binding_id, "model": MODEL, "instruction": "生成周报"}
    return {"id": node_id, "type": "skill", "config": {**base, **config}}


def tool(binding_id: str, operation_name: str) -> dict[str, Any]:
    config = {"binding_id": binding_id, "operation": operation_name}
    return {"id": "tool", "type": "tool", "config": config}


def chain(*nodes: dict[str, Any]) -> Graph:
    ordered = [START, *nodes, ANSWER]
    edges = [
        {"source": a["id"], "source_handle": "out", "target": b["id"]}
        for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


def in_loop(node: dict[str, Any]) -> Graph:
    loop = {"id": "loop", "type": "loop"}
    nodes = [START, loop, {**node, "parent_id": "loop"}, ANSWER]
    edges = [
        {"source": "start", "source_handle": "out", "target": "loop"},
        {"source": "loop", "source_handle": "body", "target": node["id"]},
        {"source": "loop", "source_handle": "out", "target": "answer"},
    ]
    return Graph.model_validate({"dsl_version": 1, "kind": "chat", "nodes": nodes, "edges": edges})


def pdf(*, publish: bool = False) -> FakeToolhub:
    """b_pdf 是带脚本的技能，b_search 是普通工具。"""
    scripts = [skill_script("b_pdf", "render")]
    if publish:
        scripts.append(skill_script("b_pdf", "publish", side_effect=True))
    return FakeToolhub(
        bindings={"b_search": (operation("b_search", "search"),)},
        skills={"b_pdf": skill("b_pdf", "pdf-report", *scripts)},
    )


async def check(toolhub: FakeToolhub, graph: Graph, **options: Any) -> list[Issue]:
    tools = ToolhubCheck(toolhub, agent_id=AGENT_ID, principal=USER)
    options.setdefault("with_permissions", True)
    return await tools.check(graph, AgentKind.CHAT, **options)


def view(issues: list[Issue]) -> list[tuple[str, str | None, str | None]]:
    return [(item.code.value, item.node_id, item.path) for item in issues]


class NoResources:
    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


# ---------------------------------------------------------------- 取值


async def test_output_schema_fields() -> None:
    fields = [
        {"name": "text", "type": "string"},  # 字段都在 data 里，和 text 输出不冲突
        {"name": "Title", "type": "string"},
        {"name": "pages", "type": "array[file]"},
        {"name": "text", "type": "number"},
    ]
    graph = chain(skill_node(output_schema={"fields": fields}))
    issues = await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())
    base = "/config/output_schema/fields"
    assert view(issues) == [
        ("FIELD_INVALID", "s1", f"{base}/1/name"),
        ("FIELD_INVALID", "s1", f"{base}/2/type"),
        ("NAME_DUPLICATE", "s1", f"{base}/3/name"),
    ]


@pytest.mark.parametrize("name", sorted(SKILL_FUNCTION_NAMES))
def test_skill_function_names_are_reserved_for_agent_tools(name: str) -> None:
    """不管带没带技能都不能用：以后加上技能时不会突然撞名。"""
    graph = chain(agent(agent_tools=[{"agent_id": "agt_2", "name": name}]))
    issues = agent_tool_issues(graph)
    assert view(issues) == [("HANDLE_RESERVED", "agent", "/config/agent_tools/0/name")]
    assert issues[0].params == {"name": name}


# ---------------------------------------------------------------- 绑定


async def test_skills_are_checked_as_a_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    toolhub = pdf()
    seen: list[list[tuple[str, str | None]]] = []

    async def check_bindings(agent_id: str, refs: Any, principal: Principal) -> list[BindingIssue]:
        seen.append(list(refs))
        return []

    monkeypatch.setattr(toolhub, "check_bindings", check_bindings)
    graph = chain(agent("b_pdf", tool_binding_ids=["b_search"]), skill_node())
    assert await check(toolhub, graph) == []
    assert seen == [[("b_search", None), ("b_pdf", None)]]


async def test_a_binding_of_another_type_is_reported_where_it_is_picked() -> None:
    graph = chain(
        agent("b_search", "b_pdf", tool_binding_ids=["b_search", "b_pdf"]),
        skill_node("b_search"),
        tool("b_pdf", "render"),
    )
    assert view(await check(pdf(), graph)) == [
        ("FIELD_INVALID", "agent", "/config/tool_binding_ids/1"),
        ("SKILL_BINDING_INVALID", "agent", f"{SKILL_IDS}/0"),
        ("SKILL_BINDING_INVALID", "s1", "/config/skill_binding_id"),
        ("FIELD_INVALID", "tool", "/config/binding_id"),
    ]


@pytest.mark.parametrize(
    "code",
    [
        "TOOL_BINDING_NOT_FOUND",
        "TOOL_REVOKED",
        "TOOL_DISABLED",
        "TOOL_NOT_USABLE",
        "PACKAGE_CONFIG_MISSING",
        "FUNCTION_CONFIG_MISSING",
    ],
)
async def test_toolhub_codes_land_on_the_skill(code: str) -> None:
    toolhub = pdf()
    if code == "TOOL_BINDING_NOT_FOUND":
        toolhub.skills.clear()
    toolhub.issues = [BindingIssue("b_pdf", None, code)]
    graph = chain(agent("b_pdf"), skill_node())
    assert view(await check(toolhub, graph)) == [
        (code, "agent", f"{SKILL_IDS}/0"),
        (code, "s1", "/config/skill_binding_id"),
    ]


async def test_a_skill_without_scripts_is_usable() -> None:
    toolhub = FakeToolhub(skills={"b_guide": skill("b_guide", "brand-guide")})
    assert await check(toolhub, chain(agent("b_guide"), skill_node("b_guide"))) == []


async def test_skill_names_are_unique_in_a_node() -> None:
    toolhub = FakeToolhub(
        skills={
            "b_a": skill("b_a", "pdf-report"),
            "b_b": skill("b_b", "pdf-report"),
            "b_c": skill("b_c", "brand-guide"),
        }
    )
    issues = await check(toolhub, chain(agent("b_a", "b_c", "b_b"), agent("b_b", node_id="a2")))
    assert view(issues) == [("NAME_DUPLICATE", "agent", f"{SKILL_IDS}/2")]
    assert issues[0].params == {"name": "pdf-report"}


async def test_skills_take_three_functions() -> None:
    operations = tuple(operation("b_many", f"op_{index}") for index in range(62))
    toolhub = FakeToolhub(
        bindings={"b_many": operations}, skills={"b_pdf": skill("b_pdf", "pdf-report")}
    )
    assert await check(toolhub, chain(agent(tool_binding_ids=["b_many"]))) == []
    issues = await check(toolhub, chain(agent("b_pdf", tool_binding_ids=["b_many"])))
    assert [item.code.value for item in issues] == ["TOOL_FUNCTIONS_TOO_MANY"]


@pytest.mark.parametrize(
    ("node", "path"),
    [(agent("b_pdf"), SKILL_IDS), (skill_node(), "/config/skill_binding_id")],
)
async def test_confirming_scripts_cannot_run_in_containers(node: dict[str, Any], path: str) -> None:
    assert await check(pdf(), in_loop(node)) == []
    issues = await check(pdf(publish=True), in_loop(node))
    assert view(issues) == [("CONTAINER_PAUSE_UNSUPPORTED", node["id"], path)]
    assert issues[0].params == {"binding_id": "b_pdf", "operation": "publish"}


# ---------------------------------------------------------------- 模型和快照


async def checker_with(
    monkeypatch: pytest.MonkeyPatch, toolhub: FakeToolhub, *capabilities: ModelCapability
) -> ResourceChecker:
    install_fake_targets(monkeypatch).add(CHAT_MODEL, capabilities=set(capabilities))
    grants = InMemoryIamStore()
    await grants.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.MODEL,
            resource_id=CHAT_MODEL,
            subject=Subject(SubjectType.USER, USER.user_id),
            level=Level.USE,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )
    return ResourceChecker(
        NO_SESSION,
        principal=USER,
        grants=grants,
        resources=BoundResources({}),
        toolhub=toolhub,
        agent_id=AGENT_ID,
    )


@pytest.mark.parametrize(
    ("capabilities", "failing"),
    [
        # 一种缺的能力报一处：s2 两种都缺
        ((), ["agent", "s1", "s2", "s2"]),
        ((ModelCapability.TOOL_CALL,), ["s2"]),
        ((ModelCapability.TOOL_CALL, ModelCapability.JSON_OBJECT), []),
    ],
)
async def test_model_capabilities(
    monkeypatch: pytest.MonkeyPatch, capabilities: tuple[ModelCapability, ...], failing: list[str]
) -> None:
    checker = await checker_with(monkeypatch, pdf(), *capabilities)
    schema = {"fields": [{"name": "title", "type": "string"}]}
    graph = chain(agent("b_pdf"), skill_node(), skill_node(node_id="s2", output_schema=schema))
    issues = await checker.check(graph, kind=graph.kind, with_permissions=True)
    assert [item.node_id for item in issues] == failing
    assert {item.path for item in issues} <= {"/config/model/model_or_route"}


async def compiled(
    monkeypatch: pytest.MonkeyPatch, graph: Graph, toolhub: FakeToolhub, settings: Settings
) -> Snapshot:
    checker = await checker_with(monkeypatch, toolhub, ModelCapability.TOOL_CALL)
    return await compile_snapshot(
        graph, kind=graph.kind, settings=settings, checker=checker, published_by=USER.user_id
    )


async def test_snapshot_records_scripts(
    monkeypatch: pytest.MonkeyPatch, test_settings: Settings
) -> None:
    snapshot = await compiled(
        monkeypatch, chain(agent("b_pdf"), skill_node()), pdf(publish=True), test_settings
    )
    dumped = snapshot.model_dump(mode="json")
    assert dumped["bindings"] == {
        "b_pdf": {
            "operations": [
                {
                    "operation": name,
                    "function_name": "run_skill_script",
                    "requires_confirmation": confirm,
                }
                for name, confirm in (("render", False), ("publish", True))
            ]
        }
    }
    assert dumped["resources"]["bindings"] == ["b_pdf"]
    assert dumped["harness"]["agent"] == "agent-loop/2"
    assert snapshot_pauses(snapshot)


async def test_runtime_recheck_ignores_scripts_that_are_gone(
    monkeypatch: pytest.MonkeyPatch, test_settings: Settings
) -> None:
    """技能跟着当前版本走：快照记过、升级以后没了的脚本不查，只按绑定整体查。"""
    toolhub = pdf(publish=True)
    snapshot = await compiled(monkeypatch, chain(agent("b_pdf")), toolhub, test_settings)
    assert not snapshot_pauses(
        await compiled(monkeypatch, chain(agent("b_pdf")), pdf(), test_settings)
    )
    toolhub.issues = [
        BindingIssue("b_pdf", "publish", "TOOL_OPERATION_NOT_FOUND"),
        BindingIssue("b_pdf", None, "TOOL_DISABLED"),
    ]
    tools = ToolhubCheck(toolhub, agent_id=AGENT_ID, principal=USER)
    assert view(await tools.check_snapshot(snapshot)) == [
        ("TOOL_DISABLED", "agent", f"{SKILL_IDS}/0")
    ]
