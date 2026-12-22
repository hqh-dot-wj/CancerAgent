"""运行时复查（docs/design/agent-v1.md 第 13.4 节）：按快照发布人的权限再查一遍，不连数据库。

check_snapshot_resources 换成替身：按 scope 里的解析器和授权查知识库的使用权，和 A2 的实现
走同一套 IAM 调用（batch_allowed_actions）。

- 按发布人的权限查，不是按发起运行的人；
- 发布人失去知识库的使用权、知识库被删：REPUBLISH_REQUIRED，message 写明是哪个知识库；
- 发布人停用或删除：REPUBLISH_REQUIRED，不再往下查。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from app.agent import service as agent_service
from app.agent.dsl import Snapshot, SnapshotResources, default_graph
from app.agent.enums import AgentKind
from app.agent.validation.report import Issue, IssueCode, make_issue
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord, NewUser, UserRecord, UserStatus
from app.iam.resource_deps import batch_allowed_actions
from app.iam.resources import ResourceRef, ResourceRegistry
from app.runtime.access import make_access_check
from app.runtime.enums import RunErrorCode
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.iam_app import FakeResolver
from tests.helpers.iam_memory_store import InMemoryIamStore

pytestmark = pytest.mark.security

KB_ID = "6f1c2c1e-0000-7000-8000-00000000000a"
KB = ResourceType.KNOWLEDGE_BASE
# 复查不用会话：替身和内存存储都忽略它
NO_SESSION: Any = object()
# 快照里没有工具和 HTTP 请求，agent_id 只是按 AccessCheck 的签名传
AGENT_ID = "00000000-0000-0000-0000-000000000001"


@dataclass
class StandInCheck:
    """check_snapshot_resources 的替身：只查知识库，记下按谁的权限查的。"""

    principals: list[str] = field(default_factory=list)

    async def __call__(
        self, session: Any, scope: agent_service.AccessScope, snapshot: Snapshot
    ) -> list[Issue]:
        self.principals.append(scope.principal.user_id)
        resolver = scope.resources.resolver(KB)
        issues: list[Issue] = []
        for kb_id in snapshot.resources.knowledge_bases:
            ref = await resolver.get_resource(kb_id) if resolver is not None else None
            if ref is None:
                issues.append(make_issue(IssueCode.KB_NOT_FOUND, params={"kb_id": kb_id}))
                continue
            actions = await batch_allowed_actions(scope.principal, scope.grants, [ref])
            if "use" not in actions.get(kb_id, frozenset()):
                issues.append(make_issue(IssueCode.KB_NOT_USABLE, params={"kb_id": kb_id}))
        return issues


@dataclass
class World:
    store: InMemoryIamStore
    kbs: FakeResolver
    check: StandInCheck
    publisher: UserRecord
    owner: UserRecord

    def snapshot(self, published_by: str | None = None) -> Snapshot:
        return make_snapshot(
            default_graph(AgentKind.CHAT),
            published_by=published_by or self.publisher.id,
            resources=SnapshotResources(knowledge_bases=[KB_ID]),
        )

    async def run_check(self, snapshot: Snapshot) -> Any:
        registry = ResourceRegistry()
        registry.register(KB, lambda session: self.kbs)
        access_check = make_access_check(registry, store_factory=lambda session: self.store)
        return await access_check(NO_SESSION, snapshot, AGENT_ID)


async def _user(store: InMemoryIamStore, username: str) -> UserRecord:
    return await store.create_user(
        NewUser(
            username=username,
            display_name=username,
            password_hash="!unusable",
            must_change_password=False,
        )
    )


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> World:
    store = InMemoryIamStore()
    publisher = await _user(store, "publisher")
    owner = await _user(store, "kb_owner")
    kbs = FakeResolver()
    kbs.add(ResourceRef(KB, KB_ID, owner_id=owner.id, name="产品手册"))
    await store.upsert_resource_grant(
        GrantRecord(
            resource_type=KB,
            resource_id=KB_ID,
            subject=Subject(SubjectType.USER, publisher.id),
            level=Level.USE,
            granted_by=None,
            granted_at=datetime.now(UTC),
        )
    )
    check = StandInCheck()
    monkeypatch.setattr(agent_service, "check_snapshot_resources", check)
    return World(store=store, kbs=kbs, check=check, publisher=publisher, owner=owner)


async def test_checks_with_the_publishers_permissions(world: World) -> None:
    assert await world.run_check(world.snapshot()) is None
    assert world.check.principals == [world.publisher.id]


async def test_publisher_losing_kb_use_requires_republish(world: World) -> None:
    await world.store.delete_resource_grants(KB, KB_ID)
    error = await world.run_check(world.snapshot())
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED
    assert KB_ID in error.message
    # 知识库的所有者照样能用：按谁的权限查，结果就跟着谁
    assert await world.run_check(world.snapshot(world.owner.id)) is None


async def test_deleted_kb_requires_republish(world: World) -> None:
    world.kbs.refs.clear()
    error = await world.run_check(world.snapshot())
    assert error is not None
    assert error.code == RunErrorCode.REPUBLISH_REQUIRED


async def test_disabled_or_missing_publisher_requires_republish(world: World) -> None:
    await world.store.update_user(world.publisher.id, {"status": UserStatus.DISABLED})
    disabled = await world.run_check(world.snapshot())
    missing = await world.run_check(world.snapshot("usr_gone"))
    for error in (disabled, missing):
        assert error is not None
        assert error.code == RunErrorCode.REPUBLISH_REQUIRED
    assert world.check.principals == []
