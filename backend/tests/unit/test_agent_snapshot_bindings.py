"""快照里的工具绑定（docs/design/agent-v1.md 第 12.3、17 节）。

- bindings：每个用到的绑定一项，记下操作名、函数名和要不要确认；智能体节点整体用的记全部可调用的
  操作，只被工具节点用的记它们选的操作；同一个绑定合并成一项，顺序同 describe_bindings；
- resources.bindings、resources.http_credentials 记 ID，按图里第一次出现的顺序；
- 校验和编快照共用一次描述查询；图里没有工具时不调 toolhub，bindings 为空；
- 调试的临时快照走同一个编译函数，按草稿所属的智能体问 toolhub；scope 里没给 toolhub 时
  用引擎的那一份。
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent import service
from app.agent.dsl import Graph, Snapshot, default_graph
from app.agent.enums import AgentKind
from app.agent.service import AccessScope
from app.agent.validation.resources import ResourceChecker
from app.agent.versions import compile_snapshot
from app.core.config import Settings
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resources import BoundResources
from app.model_hub.domain import ModelCapability
from app.runtime import service as runtime_service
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
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.unit

AGENT_ID = "agt_1"
USER = Principal(
    user_id="u_pub", username="publisher", display_name="发布人", permissions=frozenset()
)
NO_SESSION: Any = object()
TIMEOUT_MS = 30000
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}


@dataclass
class Toolhub:
    """toolhub 替身：describe 按 bindings 给出操作，绑定和 HTTP 目标都没有问题；记下描述了什么。"""

    bindings: dict[str, tuple[OperationDescriptor, ...]] = field(default_factory=dict)
    described: list[tuple[str, list[str]]] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        self.described.append((agent_id, list(binding_ids)))
        return {key: self.bindings[key] for key in binding_ids if key in self.bindings}

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        return {}

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        return []

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        return None

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("编快照不调用工具")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("编快照不发请求")


class NoToolhub(Toolhub):
    """图里没有工具：调到就失败。"""

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        raise AssertionError("图里没有工具，不该调 toolhub")


def op(binding_id: str, name: str, *, confirm: bool = False) -> OperationDescriptor:
    return OperationDescriptor(
        binding_id=binding_id,
        operation=name,
        function_name=f"{binding_id}__{name}",
        title=name,
        description="",
        input_schema={"type": "object", "properties": {}},
        output_schema=None,
        side_effect=confirm,
        requires_confirmation=confirm,
        timeout_ms=TIMEOUT_MS,
    )


def recorded(binding_id: str, name: str, *, confirm: bool = False) -> dict[str, Any]:
    return {
        "operation": name,
        "function_name": f"{binding_id}__{name}",
        "requires_confirmation": confirm,
    }


BINDINGS = {
    "b_search": (op("b_search", "search"), op("b_search", "suggest")),
    "b_mail": (op("b_mail", "send", confirm=True), op("b_mail", "draft")),
    "b_files": (op("b_files", "read"), op("b_files", "write", confirm=True), op("b_files", "rm")),
}


def tool(node_id: str, binding_id: str, operation: str) -> dict[str, Any]:
    config = {"binding_id": binding_id, "operation": operation}
    return {"id": node_id, "type": "tool", "config": config}


def http(node_id: str, credential_id: str | None = None) -> dict[str, Any]:
    config: dict[str, Any] = {"url": f"https://{node_id}.example.com/v1"}
    if credential_id is not None:
        config["auth"] = {"kind": "credential", "credential_id": credential_id}
    return {"id": node_id, "type": "http_request", "config": config}


def agent(*binding_ids: str) -> dict[str, Any]:
    config = {
        "model": {"model_or_route": CHAT_MODEL},
        "query": "{{#start.query#}}",
        "tool_binding_ids": list(binding_ids),
    }
    return {"id": "agent", "type": "agent", "config": config}


def chain(*nodes: dict[str, Any]) -> Graph:
    ordered = [START, *nodes, ANSWER]
    edges = [
        {"source": a["id"], "source_handle": "out", "target": b["id"]}
        for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


@pytest.fixture
async def store(monkeypatch: pytest.MonkeyPatch) -> InMemoryIamStore:
    """模型能调工具，发布人有它的使用权。"""
    install_fake_targets(monkeypatch).add(CHAT_MODEL, capabilities={ModelCapability.TOOL_CALL})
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
    return grants


async def compile_with(
    graph: Graph, toolhub: Toolhub, store: InMemoryIamStore, settings: Settings
) -> Snapshot:
    checker = ResourceChecker(
        NO_SESSION,
        principal=USER,
        grants=store,
        resources=BoundResources({}),
        toolhub=toolhub,
        agent_id=AGENT_ID,
    )
    return await compile_snapshot(
        graph, kind=graph.kind, settings=settings, checker=checker, published_by=USER.user_id
    )


async def test_bindings_record_the_operations_in_use(
    store: InMemoryIamStore, test_settings: Settings
) -> None:
    toolhub = Toolhub(bindings=dict(BINDINGS))
    graph = chain(
        agent("b_search", "b_mail"),
        tool("t1", "b_search", "search"),
        tool("t2", "b_files", "rm"),
        tool("t3", "b_files", "read"),
        tool("t4", "b_files", "rm"),
        http("h1", "hcred_1"),
        http("h2"),
        http("h3", "hcred_2"),
        http("h4", "hcred_1"),
    )
    snapshot = await compile_with(graph, toolhub, store, test_settings)
    dumped = snapshot.model_dump(mode="json")
    assert dumped["bindings"] == {
        # 智能体节点整体用的：全部可调用的操作，和工具节点选的合在一起
        "b_search": {
            "operations": [recorded("b_search", "search"), recorded("b_search", "suggest")]
        },
        "b_mail": {
            "operations": [recorded("b_mail", "send", confirm=True), recorded("b_mail", "draft")]
        },
        # 只被工具节点用的：选的操作，顺序同 describe_bindings
        "b_files": {"operations": [recorded("b_files", "read"), recorded("b_files", "rm")]},
    }
    assert dumped["resources"]["bindings"] == ["b_search", "b_mail", "b_files"]
    assert dumped["resources"]["http_credentials"] == ["hcred_1", "hcred_2"]
    # 校验和编快照共用一次描述查询
    assert toolhub.described == [(AGENT_ID, ["b_search", "b_mail", "b_files"])]


async def test_graph_without_tools_has_no_bindings(
    store: InMemoryIamStore, test_settings: Settings
) -> None:
    snapshot = await compile_with(chain(agent()), NoToolhub(), store, test_settings)
    assert snapshot.bindings == {}
    assert (snapshot.resources.bindings, snapshot.resources.http_credentials) == ([], [])


async def test_http_only_graph_records_credentials_without_bindings(
    store: InMemoryIamStore, test_settings: Settings
) -> None:
    snapshot = await compile_with(chain(http("h1", "hcred_1")), NoToolhub(), store, test_settings)
    assert snapshot.bindings == {}
    assert snapshot.resources.http_credentials == ["hcred_1"]


async def test_debug_snapshot_asks_about_the_drafts_agent(
    store: InMemoryIamStore, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = chain(agent("b_mail"), tool("t1", "b_files", "read"))
    row = SimpleNamespace(
        id=uuid.UUID("6f1c2c1e-0000-7000-8000-0000000000aa"),
        draft_revision=3,
        draft=graph.model_dump(mode="json"),
        kind=AgentKind.CHAT.value,
    )

    async def active_agent(session: Any, agent_id: str) -> SimpleNamespace | None:
        return row if agent_id == str(row.id) else None

    monkeypatch.setattr(service, "_active_agent", active_agent)
    monkeypatch.setattr(service, "get_settings", lambda: test_settings)
    toolhub = Toolhub(bindings=dict(BINDINGS))
    scope = AccessScope(principal=USER, grants=store, resources=BoundResources({}), toolhub=toolhub)
    compiled = await service.compile_debug_snapshot(
        NO_SESSION, scope, agent_id=str(row.id), draft_revision=3
    )
    assert compiled.agent_version_id is None
    assert list(compiled.snapshot.bindings) == ["b_mail", "b_files"]
    assert [item.operation for item in compiled.snapshot.bindings["b_files"].operations] == ["read"]
    assert toolhub.described == [(str(row.id), ["b_mail", "b_files"])]


@pytest.mark.parametrize("given", [False, True])
async def test_debug_runs_compile_with_the_engines_toolhub(
    store: InMemoryIamStore, monkeypatch: pytest.MonkeyPatch, given: bool
) -> None:
    engine_toolhub, own_toolhub = Toolhub(), Toolhub()
    seen: list[object] = []
    run_id = uuid.uuid4()

    async def create_debug_run(
        session: Any, scope: AccessScope, settings: Any, *, agent_id: str, data: Any
    ) -> SimpleNamespace:
        seen.append(scope.toolhub)
        return SimpleNamespace(run_id=run_id, kind=AgentKind.CHAT)

    class Session:
        async def commit(self) -> None:
            seen.append("commit")

    class Runtime:
        deps = SimpleNamespace(toolhub=engine_toolhub, settings=None)

        async def launch(self, launched: uuid.UUID, kind: AgentKind) -> None:
            seen.append(launched)

    monkeypatch.setattr(runtime_service, "create_debug_run", create_debug_run)
    scope = AccessScope(
        principal=USER,
        grants=store,
        resources=BoundResources({}),
        toolhub=own_toolhub if given else None,
    )
    runtime: Any = Runtime()
    await runtime_service.start_debug_run(
        Session(), scope, runtime, agent_id=AGENT_ID, data=SimpleNamespace()
    )
    assert seen == [own_toolhub if given else engine_toolhub, "commit", run_id]


@pytest.mark.parametrize(
    ("graph", "uses"),
    [
        (default_graph(AgentKind.CHAT), False),
        (chain(agent()), False),
        (chain(agent("b_mail")), True),
        (chain(tool("t1", "b_files", "read")), True),
        (chain(http("h1")), True),
    ],
)
def test_whether_a_snapshot_needs_toolhub(graph: Graph, uses: bool) -> None:
    snapshot = make_snapshot(graph, published_by=USER.user_id)
    assert service.snapshot_uses_toolhub(snapshot) is uses
