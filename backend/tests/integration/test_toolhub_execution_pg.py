"""执行侧的 SQL 仓储和只读短会话（docs/design/toolhub-v1.md 8.1–8.6，真实 PostgreSQL）。

- 取数：绑定连工具、绑定的操作左连接操作定义、call_operation 的一条连接查询、候选白名单规则、
  HTTP 凭据，都按 agent_id 过滤；会话关掉以后 ORM 行照样能读；
- 两种写：last_call_error 不动 version 和 updated_at；next_sync_at 只对启用的工具、冷却期外、
  还没到期的生效；
- 只读会话里写库被数据库拒绝；ToolhubServiceImpl 接真实会话工厂跑通描述、发布校验、调用，
  失败时 last_call_error 落库。
"""

from __future__ import annotations

import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.utils import new_prefixed_id, utcnow
from app.iam.permissions import Level
from app.toolhub.enums import ReviewStatus, ToolStatus
from app.toolhub.execution.reading import Reader
from app.toolhub.execution.secrets import SecretColumn, encrypt_secret
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.repo.execution import ExecutionRepo
from app.toolhub.service import ToolCallContext, ToolhubDeps
from app.toolhub.tables import (
    EGRESS_RULE_ID_PREFIX,
    HTTP_CREDENTIAL_ID_PREFIX,
    EgressRuleTable,
    HttpCredentialTable,
    InstalledToolTable,
)
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.toolhub_admin_seed import (
    ADMIN_ID,
    definition,
    make_binding,
    make_link,
    make_operation,
    make_tool,
)
from tests.helpers.toolhub_execution_fakes import (
    AGENT_A,
    AGENT_B,
    CIPHER,
    PUBLISHER,
    SERVER_URL,
    TOKEN,
    FakeCaller,
    FakeGrantStore,
    allow_target,
    failed,
)

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


async def _seed(factory: Factory) -> dict[str, Any]:
    """AGENT_A 一个绑定（选了 approved、pending、gone 三个操作），AGENT_B 一个绑定。"""
    tool = make_tool()
    tool.server_url_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_URL, tool.id, SERVER_URL)
    tool.secret_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool.id, TOKEN)
    approved = make_operation(
        tool,
        "search",
        position=1,
        current_definition=definition("search", input_schema={"type": "object"}),
    )
    pending = make_operation(tool, "draft", position=0, status=ReviewStatus.PENDING)
    mine = make_binding(tool, AGENT_A, "crm")
    theirs = make_binding(tool, AGENT_B, "crm")
    links = [
        make_link(mine, "search", "crm_search"),
        make_link(mine, "draft", "crm_draft"),
        make_link(mine, "gone", "crm_gone"),
        make_link(theirs, "search", "crm_search"),
    ]
    async with factory() as session:
        session.add(tool)
        await session.flush()
        session.add_all([approved, pending, mine, theirs])
        await session.flush()
        session.add_all(links)
        await session.commit()
    return {"tool": tool, "mine": mine, "theirs": theirs}


async def test_reads_filter_by_agent_and_survive_session_close(
    pg_session_factory: Factory,
) -> None:
    seeded = await _seed(pg_session_factory)
    mine, theirs = seeded["mine"].id, seeded["theirs"].id

    async with pg_session_factory() as session:
        repo = ExecutionRepo(session)
        bound = await repo.load_bindings(str(AGENT_A), [mine, theirs, "bind_missing"])
        operations = await repo.load_binding_operations(str(AGENT_A), [mine, theirs])
        none = await repo.load_bindings("not-a-uuid", [mine])

    assert [item.binding.id for item in bound] == [mine]
    assert bound[0].tool.name == seeded["tool"].name
    assert bound[0].binding.agent_id == AGENT_A
    assert [(op.operation, op.function_name) for op in operations] == [
        ("draft", "crm_draft"),
        ("gone", "crm_gone"),
        ("search", "crm_search"),
    ]
    by_name = {op.operation: op.definition for op in operations}
    assert by_name["gone"] is None
    search = by_name["search"]
    assert search is not None and search.approved_definition is not None
    assert search.approved_definition["inputSchema"] == {"type": "object"}
    draft = by_name["draft"]
    assert draft is not None and draft.approved_definition is None
    assert none == []


async def test_load_call_target(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory)
    mine = seeded["mine"].id

    async with pg_session_factory() as session:
        repo = ExecutionRepo(session)
        found = await repo.load_call_target(str(AGENT_A), mine, "search")
        unlinked = await repo.load_call_target(str(AGENT_A), mine, "delete_all")
        gone = await repo.load_call_target(str(AGENT_A), mine, "gone")
        other = await repo.load_call_target(str(AGENT_B), mine, "search")
        bad = await repo.load_call_target("x", mine, "search")

    assert found is not None and found.bound is not None
    assert found.bound.function_name == "crm_search"
    assert found.bound.definition is not None
    assert found.bound.definition.review_status == ReviewStatus.APPROVED.value
    assert found.tool.secret_enc == seeded["tool"].secret_enc
    assert unlinked is not None and unlinked.bound is None
    assert gone is not None and gone.bound is not None and gone.bound.definition is None
    assert other is None and bad is None


async def test_egress_rules_and_credentials(pg_session_factory: Factory) -> None:
    def rule(host: str, **overrides: Any) -> EgressRuleTable:
        values: dict[str, Any] = {
            "id": new_prefixed_id(EGRESS_RULE_ID_PREFIX),
            "scheme": "https",
            "host": host,
            "port": 443,
            "path_prefix": "/",
            "enabled": True,
            "created_by": ADMIN_ID,
        }
        return EgressRuleTable(**(values | overrides))

    credential_id = new_prefixed_id(HTTP_CREDENTIAL_ID_PREFIX)
    async with pg_session_factory() as session:
        session.add_all(
            [
                rule("api.example.com", path_prefix="/v1"),
                rule("*.example.com"),
                rule("api.example.com", path_prefix="/off", enabled=False),
                rule("api.example.com", port=8443),
                rule("api.example.com", scheme="http", port=443),
                rule("other.example.org"),
                HttpCredentialTable(
                    id=credential_id,
                    agent_id=AGENT_A,
                    name="crm",
                    kind="bearer",
                    secret_enc="v1:enc",
                    secret_hint="tok…",
                    allowed_origin="https://api.example.com:443",
                    created_by=ADMIN_ID,
                ),
            ]
        )
        await session.commit()

    async with pg_session_factory() as session:
        repo = ExecutionRepo(session)
        rules = await repo.load_egress_rules("https", ["api.example.com", "*.example.com"], 443)
        mine = await repo.load_http_credential(str(AGENT_A), credential_id)
        theirs = await repo.load_http_credential(str(AGENT_B), credential_id)

    assert sorted((r.host, r.path_prefix) for r in rules) == [
        ("*.example.com", "/"),
        ("api.example.com", "/v1"),
    ]
    assert mine is not None and mine.agent_id == str(AGENT_A)
    assert mine.allowed_origin == "https://api.example.com:443"
    assert theirs is None


async def test_mark_call_error_keeps_version_and_updated_at(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory)
    tool_id = seeded["tool"].id
    before = await _tool(pg_session_factory, tool_id)
    at = utcnow()

    async with pg_session_factory() as session:
        assert await ExecutionRepo(session).mark_call_error(tool_id, "连不上", at)
        assert not await ExecutionRepo(session).mark_call_error("tool_missing", "x", at)
        await session.commit()

    after = await _tool(pg_session_factory, tool_id)
    assert after.last_call_error == "连不上"
    assert after.last_call_error_at == at
    assert (after.version, after.updated_at) == (before.version, before.updated_at)


async def _tool(factory: Factory, tool_id: str) -> InstalledToolTable:
    async with factory() as session:
        row = await session.get(InstalledToolTable, tool_id)
        assert row is not None
        return row


async def _set(factory: Factory, tool_id: str, **values: Any) -> None:
    async with factory() as session:
        await session.execute(
            update(InstalledToolTable).where(InstalledToolTable.id == tool_id).values(**values)
        )
        await session.commit()


async def test_mark_resync_respects_status_cooldown_and_due(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory)
    tool_id = seeded["tool"].id
    now = utcnow()
    cooldown = 60

    async def mark() -> bool:
        async with pg_session_factory() as session:
            done = await ExecutionRepo(session).mark_resync(tool_id, now, cooldown)
            await session.commit()
            return done

    await _set(pg_session_factory, tool_id, last_synced_at=now - timedelta(seconds=10))
    assert not await mark()
    await _set(
        pg_session_factory,
        tool_id,
        last_synced_at=now - timedelta(seconds=120),
        next_sync_at=now + timedelta(hours=1),
    )
    before = await _tool(pg_session_factory, tool_id)
    assert await mark()
    after = await _tool(pg_session_factory, tool_id)
    assert after.next_sync_at == now
    assert (after.version, after.updated_at) == (before.version, before.updated_at)
    assert not await mark()
    await _set(pg_session_factory, tool_id, status=ToolStatus.DISABLED.value, next_sync_at=None)
    assert not await mark()


async def test_read_session_is_read_only(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory)
    reader = Reader(pg_session_factory, ExecutionRepo)

    with pytest.raises(DBAPIError, match="read-only"):
        async with reader.read() as (session, _repo):
            await session.execute(
                text("UPDATE installed_tool SET last_call_error = 'x' WHERE id = :id"),
                {"id": seeded["tool"].id},
            )

    assert (await _tool(pg_session_factory, seeded["tool"].id)).last_call_error is None


def _ctx(agent_id: uuid.UUID, deadline: float) -> ToolCallContext:
    return ToolCallContext(
        run_id="run_pg",
        step_id="step_1",
        node_path="tool1",
        call_id="node",
        idempotency_key="idem-pg-0001",
        user_id="usr_runner",
        agent_id=str(agent_id),
        agent_version_id=None,
        deadline=deadline,
    )


async def test_service_on_real_sessions(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    seeded = await _seed(pg_session_factory)
    tool, mine = seeded["tool"], seeded["mine"]
    grants = FakeGrantStore(levels={tool.id: Level.USE})
    caller = FakeCaller(outcomes=[failed("server", message=f"502 {TOKEN}")])
    deps = ToolhubDeps(
        settings=test_settings,
        session_factory=pg_session_factory,
        cipher=CIPHER,
        grant_store_factory=lambda _session: grants,
    )
    service = ToolhubServiceImpl(
        deps,
        caller=caller,
        overrides=ExecutionOverrides(audit=MemoryAuditSink(), target_check=allow_target),
    )

    described = await service.describe_bindings(str(AGENT_A), [mine.id])
    issues = await service.check_bindings(
        str(AGENT_A), [(mine.id, "search"), (mine.id, "draft"), (mine.id, "gone")], PUBLISHER
    )
    result = await service.call_operation(
        mine.id, "search", {}, _ctx(AGENT_A, time.monotonic() + 30)
    )
    await service.aclose()

    assert [item.operation for item in described[mine.id]] == ["search"]
    assert described[mine.id][0].tool_name == tool.name
    assert [(issue.operation, issue.code) for issue in issues] == [
        ("draft", "TOOL_OPERATION_PENDING_REVIEW"),
        ("gone", "TOOL_OPERATION_REMOVED"),
    ]
    assert result.error_code == "TOOL_FAILED"
    ((endpoint, _),) = caller.calls
    assert endpoint.server_url == SERVER_URL
    async with pg_session_factory() as session:
        stored = await session.scalar(
            select(InstalledToolTable.last_call_error).where(InstalledToolTable.id == tool.id)
        )
    assert stored is not None and TOKEN not in stored
