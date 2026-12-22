"""资源校验（docs/design/agent-v1.md 第 13.3、13.4 节）：ResourceChecker 用替身跑。

模型和路由的描述用 FakeTargets（代替 model_hub.targets.describe_targets），知识库用 IAM 的
FakeResolver，授权行用 InMemoryIamStore：

- 不存在、停用、类别不对、缺能力（JSON 输出、函数调用）、没有使用权，各报各的；
- 检索参数里另选的重排模型、查询改写模型也算模型使用，要求重排、对话类别，填了就查；
- 只查存在时不看使用权；按谁的权限查的那个人不在了，什么都不能用；
- 每类资源一次批量查询，同一个检查器里描述只查一次；
- 快照的资源清单把模型和路由分开，路由记别名；运行时复查不带节点位置。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.agent.dsl import Graph, SnapshotResources, default_graph
from app.agent.enums import AgentKind
from app.agent.validation import Issue, IssueCode
from app.agent.validation.resources import ResourceChecker
from app.agent.versions import compile_snapshot
from app.core.config import Settings
from app.core.errors import AppError
from app.iam.permissions import EVERYONE, Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.resources import BoundResources, ResourceRef
from app.model_hub.domain import ModelCapability, ModelCategory
from tests.helpers.agent_app import (
    CHAT_MODEL,
    RERANK_MODEL,
    FakeTargets,
    agent_knowledge,
    graph_with_model,
    install_fake_targets,
)
from tests.helpers.iam_app import FakeResolver
from tests.helpers.iam_memory_store import InMemoryIamStore
from tests.helpers.toolhub_fakes import FakeToolhub, operation

pytestmark = pytest.mark.unit

ROUTE = "@chat"
KB_ID = "6f1c2c1e-0000-7000-8000-000000000001"
OTHER_KB = "6f1c2c1e-0000-7000-8000-000000000002"
USER = Principal(
    user_id="u_debugger", username="debugger", display_name="调试人", permissions=frozenset()
)
# 描述查询不用会话：替身忽略它
NO_SESSION: Any = object()


@pytest.fixture
def targets(monkeypatch: pytest.MonkeyPatch) -> FakeTargets:
    return install_fake_targets(monkeypatch)


@pytest.fixture
def store() -> InMemoryIamStore:
    return InMemoryIamStore()


@pytest.fixture
def kbs() -> FakeResolver:
    resolver = FakeResolver()
    resolver.add(ResourceRef(ResourceType.KNOWLEDGE_BASE, KB_ID, owner_id="u_owner", name="手册"))
    return resolver


def _checker(
    store: InMemoryIamStore,
    kbs: FakeResolver,
    principal: Principal | None = USER,
    toolhub: FakeToolhub | None = None,
) -> ResourceChecker:
    resources = BoundResources({ResourceType.KNOWLEDGE_BASE: kbs})
    return ResourceChecker(
        NO_SESSION,
        principal=principal,
        grants=store,
        resources=resources,
        toolhub=toolhub,
        agent_id="agt_1",
    )


async def _grant_use(store: InMemoryIamStore, rtype: ResourceType, resource_id: str) -> None:
    await store.upsert_resource_grant(
        GrantRecord(
            resource_type=rtype,
            resource_id=resource_id,
            subject=Subject(SubjectType.USER, USER.user_id),
            level=Level.USE,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )


def _summary(issues: list[Issue]) -> list[tuple[IssueCode, str | None, str | None, Any]]:
    return [(issue.code, issue.node_id, issue.path, issue.params) for issue in issues]


def _with_nodes(*nodes: dict[str, Any], kind: AgentKind = AgentKind.CHAT) -> Graph:
    data = default_graph(kind).model_dump(mode="json")
    data["nodes"] += list(nodes)
    return Graph.model_validate(data)


async def _check(checker: ResourceChecker, graph: Graph, *, with_permissions: bool) -> list[Issue]:
    return await checker.check(graph, kind=graph.kind, with_permissions=with_permissions)


async def test_missing_disabled_and_wrong_category(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add("mdl_off", enabled=False)
    targets.add("mdl_embed", category=ModelCategory.EMBEDDING)
    graph = graph_with_model(model="mdl_gone", fallback_models=["mdl_off", "mdl_embed"])
    issues = await _check(_checker(store, kbs), graph, with_permissions=False)
    assert _summary(issues) == [
        (
            IssueCode.MODEL_NOT_FOUND,
            "agent",
            "/config/model/model_or_route",
            {"model": "mdl_gone"},
        ),
        (IssueCode.MODEL_DISABLED, "agent", "/config/fallback_models/0", {"model": "mdl_off"}),
        (
            IssueCode.MODEL_CAPABILITY_MISSING,
            "agent",
            "/config/fallback_models/1",
            {"model": "mdl_embed", "capability": "llm"},
        ),
    ]


async def test_capabilities_follow_the_node(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add("mdl_json", capabilities={ModelCapability.JSON_OBJECT})
    model = {"model_or_route": CHAT_MODEL}
    json_llm = {
        "id": "llm",
        "type": "llm",
        "config": {"model": model, "response_format": {"kind": "json", "fields": []}},
    }
    text_llm = {"id": "llm_text", "type": "llm", "config": {"model": model}}
    classifier = {
        "id": "classify",
        "type": "question_classifier",
        "config": {"model": {"model_or_route": "mdl_json"}},
    }
    extractor = {"id": "extract", "type": "parameter_extractor", "config": {"model": model}}
    graph = _with_nodes(json_llm, text_llm, classifier, extractor)
    issues = await _check(_checker(store, kbs), graph, with_permissions=False)
    missing = {"model": CHAT_MODEL, "capability": "json_schema"}
    assert _summary(issues) == [
        (IssueCode.MODEL_CAPABILITY_MISSING, "llm", "/config/model/model_or_route", missing),
        (IssueCode.MODEL_CAPABILITY_MISSING, "extract", "/config/model/model_or_route", missing),
    ]


async def test_agent_with_tools_needs_tool_calling(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add("mdl_tools", capabilities={ModelCapability.TOOL_CALL})
    # 绑定本身没有问题（工具的检查见 test_agent_validation_tools.py），这里只看模型的能力
    toolhub = FakeToolhub(bindings={"b1": (operation("b1", "search"),)})
    checker = _checker(store, kbs, toolhub=toolhub)
    plain = await _check(checker, graph_with_model(tool_binding_ids=["b1"]), with_permissions=False)
    assert [(issue.code, issue.params["capability"]) for issue in plain] == [
        (IssueCode.MODEL_CAPABILITY_MISSING, "tool_call")
    ]
    tools = graph_with_model(model="mdl_tools", tool_binding_ids=["b1"])
    assert await _check(checker, tools, with_permissions=False) == []


async def test_use_permission_is_checked_only_when_asked(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add(ROUTE, resource_id="mrt_chat")
    graph = graph_with_model(fallback_models=[ROUTE])
    checker = _checker(store, kbs)
    assert await _check(checker, graph, with_permissions=False) == []
    denied = await _check(checker, graph, with_permissions=True)
    assert [(issue.code, issue.path) for issue in denied] == [
        (IssueCode.MODEL_NOT_USABLE, "/config/model/model_or_route"),
        (IssueCode.MODEL_NOT_USABLE, "/config/fallback_models/0"),
    ]
    # 路由的使用权按路由的资源 ID（mrt_）算
    await _grant_use(store, ResourceType.MODEL, CHAT_MODEL)
    await _grant_use(store, ResourceType.MODEL, "mrt_chat")
    assert await _check(checker, graph, with_permissions=True) == []


async def test_everyone_grant_and_model_manage_both_allow_use(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    graph = graph_with_model()
    manager = Principal(
        user_id="u_m", username="m", display_name="m", permissions=frozenset({"model.manage"})
    )
    assert await _check(_checker(store, kbs, manager), graph, with_permissions=True) == []
    await store.upsert_resource_grant(
        GrantRecord(
            resource_type=ResourceType.MODEL,
            resource_id=CHAT_MODEL,
            subject=EVERYONE,
            level=Level.USE,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )
    assert await _check(_checker(store, kbs), graph, with_permissions=True) == []


async def test_nobody_can_use_anything(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    """按谁的权限查的那个人已停用、已删除：每个资源都没有使用权，存在性照常报。"""
    targets.add(CHAT_MODEL)
    await _grant_use(store, ResourceType.MODEL, CHAT_MODEL)
    graph = graph_with_model(knowledge={"kb_ids": [KB_ID, OTHER_KB]})
    issues = await _check(_checker(store, kbs, None), graph, with_permissions=True)
    assert [(issue.code, issue.params) for issue in issues] == [
        (IssueCode.MODEL_NOT_USABLE, {"model": CHAT_MODEL}),
        (IssueCode.KB_NOT_USABLE, {"kb_id": KB_ID}),
        (IssueCode.KB_NOT_FOUND, {"kb_id": OTHER_KB}),
    ]


async def test_knowledge_bases_in_both_node_types(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    await _grant_use(store, ResourceType.MODEL, CHAT_MODEL)
    retrieval = {"id": "kr", "type": "knowledge_retrieval", "config": {"kb_ids": [OTHER_KB, KB_ID]}}
    data = graph_with_model(knowledge={"kb_ids": [KB_ID]}).model_dump(mode="json")
    data["nodes"].append(retrieval)
    graph = Graph.model_validate(data)
    checker = _checker(store, kbs)
    found = await _check(checker, graph, with_permissions=False)
    assert _summary(found) == [
        (IssueCode.KB_NOT_FOUND, "kr", "/config/kb_ids/0", {"kb_id": OTHER_KB}),
    ]
    usable = await _check(checker, graph, with_permissions=True)
    assert [(issue.code, issue.node_id, issue.path) for issue in usable] == [
        (IssueCode.KB_NOT_USABLE, "agent", "/config/knowledge/kb_ids/0"),
        (IssueCode.KB_NOT_FOUND, "kr", "/config/kb_ids/0"),
        (IssueCode.KB_NOT_USABLE, "kr", "/config/kb_ids/1"),
    ]
    await _grant_use(store, ResourceType.KNOWLEDGE_BASE, KB_ID)
    usable = await _check(checker, graph, with_permissions=True)
    assert [issue.code for issue in usable] == [IssueCode.KB_NOT_FOUND]


async def test_one_description_query_per_checker(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add(ROUTE)
    classifier = {
        "id": "classify",
        "type": "question_classifier",
        "config": {"model": {"model_or_route": CHAT_MODEL}},
    }
    data = graph_with_model(fallback_models=[ROUTE, CHAT_MODEL]).model_dump(mode="json")
    data["nodes"].append(classifier)
    graph = Graph.model_validate(data)
    checker = _checker(store, kbs)
    await _check(checker, graph, with_permissions=True)
    resources = await checker.snapshot_resources(graph)
    # 去重后一次查完；之后编译快照的资源清单用缓存，不再查
    assert targets.calls == [(CHAT_MODEL, ROUTE)]
    assert resources == SnapshotResources(models=[CHAT_MODEL], routes=[ROUTE], knowledge_bases=[])


async def test_graph_without_models_skips_the_query(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    """默认草稿没选模型：不算引用（必填由结构校验报），也不发描述查询。"""
    graph = default_graph(AgentKind.TASK)
    assert await _check(_checker(store, kbs), graph, with_permissions=True) == []
    assert targets.calls == []


async def test_snapshot_resources_split_models_and_routes(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add(ROUTE)
    graph = graph_with_model(
        model=ROUTE, fallback_models=[CHAT_MODEL], knowledge={"kb_ids": [KB_ID, KB_ID]}
    )
    resources = await _checker(store, kbs).snapshot_resources(graph)
    assert resources == SnapshotResources(
        models=[CHAT_MODEL], routes=[ROUTE], knowledge_bases=[KB_ID]
    )


async def test_runtime_recheck_uses_the_snapshot_list(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL, enabled=False)
    targets.add(ROUTE)
    await _grant_use(store, ResourceType.MODEL, CHAT_MODEL)
    await _grant_use(store, ResourceType.KNOWLEDGE_BASE, KB_ID)
    resources = SnapshotResources(models=[CHAT_MODEL], routes=[ROUTE], knowledge_bases=[KB_ID])
    issues = await _checker(store, kbs).check_snapshot(resources)
    assert _summary(issues) == [
        (IssueCode.MODEL_DISABLED, None, None, {"model": CHAT_MODEL}),
        (IssueCode.MODEL_NOT_USABLE, None, None, {"model": ROUTE}),
    ]


def _retrieval_graph() -> Graph:
    """自带检索和一个知识检索节点，各自在检索参数里另选了模型；开关都关着也算。"""
    knowledge = agent_knowledge(
        [KB_ID],
        rerank_model_or_route=RERANK_MODEL,
        query_model_or_route=CHAT_MODEL,
        rerank=False,
        rewrite_query=False,
    )
    data = graph_with_model(knowledge=knowledge).model_dump(mode="json")
    options = {"rerank_model_or_route": CHAT_MODEL, "query_model_or_route": RERANK_MODEL}
    retrieval = {"kb_ids": [KB_ID], "options": options}
    data["nodes"].append({"id": "kr", "type": "knowledge_retrieval", "config": retrieval})
    return Graph.model_validate(data)


async def test_retrieval_models_need_the_right_category(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add(RERANK_MODEL, category=ModelCategory.RERANK)
    issues = await _check(_checker(store, kbs), _retrieval_graph(), with_permissions=False)
    assert _summary(issues) == [
        (
            IssueCode.MODEL_CAPABILITY_MISSING,
            "kr",
            "/config/options/rerank_model_or_route",
            {"model": CHAT_MODEL, "capability": "rerank"},
        ),
        (
            IssueCode.MODEL_CAPABILITY_MISSING,
            "kr",
            "/config/options/query_model_or_route",
            {"model": RERANK_MODEL, "capability": "llm"},
        ),
    ]


async def test_retrieval_models_need_the_use_permission(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    targets.add(CHAT_MODEL)
    targets.add(RERANK_MODEL, category=ModelCategory.RERANK)
    await _grant_use(store, ResourceType.MODEL, CHAT_MODEL)
    await _grant_use(store, ResourceType.KNOWLEDGE_BASE, KB_ID)
    issues = await _check(_checker(store, kbs), _retrieval_graph(), with_permissions=True)
    unusable = [
        (issue.node_id, issue.path) for issue in issues if issue.code == IssueCode.MODEL_NOT_USABLE
    ]
    assert unusable == [
        ("agent", "/config/knowledge/options/rerank_model_or_route"),
        ("kr", "/config/options/query_model_or_route"),
    ]


async def test_unusable_rerank_model_blocks_publish(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver, test_settings: Settings
) -> None:
    targets.add(CHAT_MODEL)
    targets.add(RERANK_MODEL, category=ModelCategory.RERANK)
    await _grant_use(store, ResourceType.MODEL, CHAT_MODEL)
    await _grant_use(store, ResourceType.KNOWLEDGE_BASE, KB_ID)
    graph = graph_with_model(knowledge=agent_knowledge([KB_ID], rerank_model_or_route=RERANK_MODEL))

    async def publish() -> Any:
        return await compile_snapshot(
            graph,
            kind=graph.kind,
            settings=test_settings,
            checker=_checker(store, kbs),
            published_by=USER.user_id,
        )

    with pytest.raises(AppError) as caught:
        await publish()
    assert caught.value.code == "GRAPH_INVALID"
    issues = caught.value.extensions["issues"]
    assert [(item["code"], item["node_id"], item["path"]) for item in issues] == [
        ("MODEL_NOT_USABLE", "agent", "/config/knowledge/options/rerank_model_or_route")
    ]
    await _grant_use(store, ResourceType.MODEL, RERANK_MODEL)
    snapshot = await publish()
    # 快照的复查清单里也有它
    assert snapshot.resources == SnapshotResources(
        models=[CHAT_MODEL, RERANK_MODEL], knowledge_bases=[KB_ID]
    )


async def test_recheck_does_not_judge_the_category(
    targets: FakeTargets, store: InMemoryIamStore, kbs: FakeResolver
) -> None:
    """快照清单不记用法：重排模型不会被当成「不是对话模型」，只查存在、状态和使用权。"""
    targets.add(RERANK_MODEL, category=ModelCategory.RERANK)
    resources = SnapshotResources(models=[RERANK_MODEL])
    checker = _checker(store, kbs)
    assert _summary(await checker.check_snapshot(resources)) == [
        (IssueCode.MODEL_NOT_USABLE, None, None, {"model": RERANK_MODEL})
    ]
    await _grant_use(store, ResourceType.MODEL, RERANK_MODEL)
    assert await checker.check_snapshot(resources) == []
