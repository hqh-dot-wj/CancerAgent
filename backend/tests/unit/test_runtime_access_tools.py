"""运行时复查工具和 HTTP 目标（agent-v1.md 第 13.4 节；toolhub-v1.md 第 8.3、8.5、11 节）。

走真的 check_snapshot_resources，toolhub 用替身，IAM 用内存存储：

- 快照用不到工具和 HTTP 请求时不调 toolhub；
- 工具节点查它选的操作，智能体节点按快照 bindings 里记的操作逐个查，HTTP 请求节点查地址的
  静态前缀和凭据；按快照发布人的权限查，不取描述；
- 问题码换成运行错误码：工具停用、操作待复核、绑定缺凭据是 TOOL_UNAVAILABLE；吊销、删除、
  失去权限是 REPUBLISH_REQUIRED；地址不允许、凭据的源对不上是 HTTP_TARGET_NOT_ALLOWED；
  智能体节点的操作被搭建者去掉不算失败；message 写明节点和资源；
- 快照要查工具却没有 toolhub 或智能体 ID：INTERNAL_ERROR，不放行。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.agent.dsl import Graph, Snapshot, SnapshotResources, default_graph
from app.agent.enums import AgentKind
from app.iam.ports import NewUser, UserRecord
from app.iam.principal import Principal
from app.iam.resources import ResourceRegistry
from app.runtime.access import make_access_check
from app.runtime.engine.context import NodeError
from app.runtime.enums import RunErrorCode
from app.toolhub.service import (
    BindingIssue,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    SkillDescriptor,
    ToolCallContext,
    ToolCallResult,
)
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.unit

AGENT_ID = "agt_1"
API = "https://api.example.com/v1/"
H1_URL = f"{API}{{{{#start.query#}}}}"
NO_SESSION: Any = object()
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}
Ref = tuple[str, str | None]
Target = tuple[str, str | None]


@dataclass
class Toolhub:
    """复查用的 toolhub 替身：按 (绑定, 操作)、(前缀, 凭据) 给问题码，记下每次查了什么。"""

    codes: dict[Ref, str] = field(default_factory=dict)
    http_codes: dict[Target, str] = field(default_factory=dict)
    checked: list[tuple[str, list[Ref], str]] = field(default_factory=list)
    http_checked: list[tuple[str, str | None, str | None]] = field(default_factory=list)

    @property
    def asked(self) -> bool:
        return bool(self.checked or self.http_checked)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        raise AssertionError("复查不取描述：操作清单在快照里")

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        raise AssertionError("复查不取描述：操作清单在快照里")

    async def check_bindings(
        self, agent_id: str, refs: Sequence[Ref], principal: Principal
    ) -> list[BindingIssue]:
        self.checked.append((agent_id, list(refs), principal.user_id))
        return [BindingIssue(b, o, self.codes[(b, o)]) for b, o in refs if (b, o) in self.codes]

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        self.http_checked.append((url, agent_id, credential_id))
        return self.http_codes.get((url, credential_id))

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("复查不调用工具")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("复查不发请求")


def chain(*nodes: dict[str, Any]) -> Graph:
    ordered = [START, *nodes, ANSWER]
    edges = [
        {"source": a["id"], "source_handle": "out", "target": b["id"]}
        for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": ordered, "edges": edges}
    )


GRAPH = chain(
    {
        "id": "agent",
        "type": "agent",
        "config": {
            "model": {"model_or_route": "mdl_chat"},
            "query": "{{#start.query#}}",
            "tool_binding_ids": ["b_search", "b_mail"],
        },
    },
    {"id": "t1", "type": "tool", "config": {"binding_id": "b_files", "operation": "read"}},
    {
        "id": "h1",
        "type": "http_request",
        "config": {
            "url": H1_URL,
            "auth": {"kind": "credential", "credential_id": "hcred_1"},
        },
    },
)
# 发布时记下的操作：智能体节点整体用的记全部，工具节点只记选的
BINDINGS = {
    "b_search": {"operations": [{"operation": "search"}, {"operation": "suggest"}]},
    "b_mail": {"operations": [{"operation": "send", "requires_confirmation": True}]},
    "b_files": {"operations": [{"operation": "read"}]},
}


def snapshot_of(graph: Graph, publisher: str) -> Snapshot:
    bindings = {
        binding_id: {
            "operations": [
                {
                    "function_name": f"{binding_id}__{item['operation']}",
                    "requires_confirmation": False,
                    **item,
                }
                for item in value["operations"]
            ]
        }
        for binding_id, value in BINDINGS.items()
    }
    resources = SnapshotResources(bindings=list(BINDINGS), http_credentials=["hcred_1"])
    plain = make_snapshot(graph, published_by=publisher, resources=resources)
    return Snapshot.model_validate({**plain.model_dump(mode="json"), "bindings": bindings})


@dataclass
class World:
    store: InMemoryIamStore
    publisher: UserRecord
    toolhub: Toolhub

    def snapshot(self, graph: Graph = GRAPH) -> Snapshot:
        return snapshot_of(graph, self.publisher.id)

    async def run_check(
        self, snapshot: Snapshot, *, wired: bool = True, agent_id: str | None = AGENT_ID
    ) -> NodeError | None:
        access_check = make_access_check(
            ResourceRegistry(),
            store_factory=lambda session: self.store,
            toolhub=self.toolhub if wired else None,
        )
        return await access_check(NO_SESSION, snapshot, agent_id)


@pytest.fixture
async def world() -> World:
    store = InMemoryIamStore()
    publisher = await store.create_user(
        NewUser(
            username="publisher",
            display_name="发布人",
            password_hash="!unusable",
            must_change_password=False,
        )
    )
    return World(store=store, publisher=publisher, toolhub=Toolhub())


async def test_snapshot_without_tools_never_asks_toolhub(world: World) -> None:
    snapshot = make_snapshot(default_graph(AgentKind.CHAT), published_by=world.publisher.id)
    assert await world.run_check(snapshot) is None
    assert not world.toolhub.asked
    # 用不到工具时没装配 toolhub、不知道智能体也能通过
    assert await world.run_check(snapshot, wired=False, agent_id=None) is None


async def test_recheck_asks_about_what_the_snapshot_recorded(world: World) -> None:
    assert await world.run_check(world.snapshot()) is None
    refs = [
        ("b_search", "search"),
        ("b_search", "suggest"),
        ("b_mail", "send"),
        ("b_files", "read"),
    ]
    assert world.toolhub.checked == [(AGENT_ID, refs, world.publisher.id)]
    assert world.toolhub.http_checked == [(H1_URL, AGENT_ID, "hcred_1")]


@pytest.mark.parametrize(
    ("ref", "code", "expected"),
    [
        (("b_files", "read"), "TOOL_DISABLED", RunErrorCode.TOOL_UNAVAILABLE),
        (("b_files", "read"), "TOOL_OPERATION_PENDING_REVIEW", RunErrorCode.TOOL_UNAVAILABLE),
        (("b_files", "read"), "CREDENTIAL_NOT_FOUND", RunErrorCode.TOOL_UNAVAILABLE),
        (("b_files", "read"), "TOOL_OPERATION_REMOVED", RunErrorCode.REPUBLISH_REQUIRED),
        (("b_files", "read"), "TOOL_OPERATION_NOT_FOUND", RunErrorCode.REPUBLISH_REQUIRED),
        (("b_files", "read"), "TOOL_REVOKED", RunErrorCode.REPUBLISH_REQUIRED),
        (("b_files", "read"), "TOOL_NOT_USABLE", RunErrorCode.REPUBLISH_REQUIRED),
        (("b_files", "read"), "TOOL_BINDING_NOT_FOUND", RunErrorCode.REPUBLISH_REQUIRED),
        (("b_files", "read"), "SOMETHING_NEW", RunErrorCode.REPUBLISH_REQUIRED),
        (("b_mail", "send"), "TOOL_DISABLED", RunErrorCode.TOOL_UNAVAILABLE),
        (("b_mail", "send"), "TOOL_REVOKED", RunErrorCode.REPUBLISH_REQUIRED),
    ],
)
async def test_tool_problems_become_run_errors(
    world: World, ref: Ref, code: str, expected: RunErrorCode
) -> None:
    world.toolhub.codes[ref] = code
    error = await world.run_check(world.snapshot())
    assert error is not None
    assert error.code == expected
    node = "t1" if ref[0] == "b_files" else "agent"
    assert f"节点 {node}" in error.message
    assert f"绑定 {ref[0]}" in error.message


async def test_operation_removed_from_an_agent_node_is_not_a_failure(world: World) -> None:
    # 搭建者从绑定里去掉了这项操作：模型只是少一个函数
    world.toolhub.codes[("b_search", "suggest")] = "TOOL_OPERATION_NOT_FOUND"
    assert await world.run_check(world.snapshot()) is None


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("HTTP_TARGET_NOT_ALLOWED", RunErrorCode.HTTP_TARGET_NOT_ALLOWED),
        ("CREDENTIAL_ORIGIN_MISMATCH", RunErrorCode.HTTP_TARGET_NOT_ALLOWED),
        ("CREDENTIAL_NOT_FOUND", RunErrorCode.REPUBLISH_REQUIRED),
        ("SOMETHING_NEW", RunErrorCode.HTTP_TARGET_NOT_ALLOWED),
    ],
)
async def test_http_problems_become_run_errors(
    world: World, code: str, expected: RunErrorCode
) -> None:
    world.toolhub.http_codes[(H1_URL, "hcred_1")] = code
    error = await world.run_check(world.snapshot())
    assert error is not None
    assert error.code == expected
    assert "节点 h1" in error.message
    assert "凭据 hcred_1" in error.message


async def test_heaviest_failure_wins(world: World) -> None:
    world.toolhub.codes[("b_files", "read")] = "TOOL_DISABLED"
    world.toolhub.codes[("b_mail", "send")] = "TOOL_REVOKED"
    world.toolhub.http_codes[(H1_URL, "hcred_1")] = "HTTP_TARGET_NOT_ALLOWED"
    error = await world.run_check(world.snapshot())
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED
    assert "绑定 b_mail" in error.message
    assert error.message.endswith("另有 2 项问题")


@pytest.mark.parametrize(("wired", "agent_id"), [(False, AGENT_ID), (True, None)])
async def test_missing_wiring_fails_closed(world: World, wired: bool, agent_id: str | None) -> None:
    error = await world.run_check(world.snapshot(), wired=wired, agent_id=agent_id)
    assert error is not None
    assert error.code == RunErrorCode.INTERNAL_ERROR
    assert not world.toolhub.asked


async def test_missing_publisher_requires_republish_first(world: World) -> None:
    error = await world.run_check(snapshot_of(GRAPH, "u_gone"))
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED
    assert not world.toolhub.asked
