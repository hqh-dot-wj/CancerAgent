"""PostgreSQL 真实数据库集成测试：验证 P0-3 独立短事务防回滚与 P1-3 消除 N+1 SQL 计数。

数据库由 tests/integration/conftest.py 的 pg_engine 夹具提供：配置 TEST_DATABASE_URL 或本地 Docker
可用时运行，否则跳过。只有「拿不到数据库」才会跳过，测试本身的失败照常报失败。
"""

from __future__ import annotations

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.model_hub.domain import (
    AuthType,
    CredentialStatus,
    DataResidency,
    DialectKind,
    HostingType,
    ProtocolKind,
    UsageLogRecord,
)
from app.model_hub.domain.snapshots import CredentialSnapshot, EndpointSnapshot, ProviderSnapshot
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.tables import ModelUsageLogTable, ProviderCredentialTable

PROVIDER_COUNT = 3
MAX_LIST_PROVIDERS_SQL = 3


def _provider_snapshot(idx: int) -> ProviderSnapshot:
    pid = f"prv_it_{idx}"
    return ProviderSnapshot(
        id=pid,
        preset_key="vllm",
        name=f"自建节点-{idx}",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.VLLM,
        auth_type=AuthType.BEARER,
        base_url=f"http://10.10.0.{idx + 1}:8000/v1",
        credentials=(
            CredentialSnapshot(
                id=f"cred_it_{idx}",
                provider_id=pid,
                label="primary",
                secret_enc="enc:v1:stub",
                secret_prefix="sk-it",
            ),
        ),
        endpoints=(
            EndpointSnapshot(
                id=f"ep_it_{idx}",
                provider_id=pid,
                name="n1",
                base_url=f"http://10.10.0.{idx + 1}:8000/v1",
            ),
        ),
    )


@pytest.mark.integration
async def test_create_provider_with_children_in_one_call(pg_engine: AsyncEngine) -> None:
    """供应商与其凭据、节点在同一次调用里写入：子表外键依赖父表，写入顺序必须正确。"""
    factory = async_sessionmaker(bind=pg_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        repo = SqlAlchemyModelHubRepository(session, session_factory=factory)
        saved = await repo.create_provider(_provider_snapshot(0))
        await session.commit()

    assert [c.id for c in saved.credentials] == ["cred_it_0"]
    assert [e.id for e in saved.endpoints] == ["ep_it_0"]
    async with factory() as verify_session:
        cred_row = await verify_session.get(ProviderCredentialTable, "cred_it_0")
        assert cred_row is not None
        assert cred_row.provider_id == "prv_it_0"


@pytest.mark.integration
async def test_pg_autonomous_usage_tx_and_selectinload_query_count(pg_engine: AsyncEngine) -> None:
    """真实 PostgreSQL 验证：外层事务回滚后用量和冷却仍在 + list_providers 固定最多 3 条 SQL。"""
    factory = async_sessionmaker(bind=pg_engine, class_=AsyncSession, expire_on_commit=False)

    # 1. 写入 3 个供应商（每个带凭据与节点）并提交作为前置数据
    async with factory() as seed_session:
        seed_repo = SqlAlchemyModelHubRepository(seed_session, session_factory=factory)
        for idx in range(PROVIDER_COUNT):
            await seed_repo.create_provider(_provider_snapshot(idx))
        await seed_session.commit()

    # 2. 验证 P0-3：主事务执行计量与冷却后故意回滚，重新查询库中两者依然存在
    async with factory() as req_session:
        repo = SqlAlchemyModelHubRepository(req_session, session_factory=factory)
        await repo.mark_credential_cooldown(
            "cred_it_0",
            status=CredentialStatus.COOLDOWN,
            cooldown_until=None,
            error_message="429 too many requests",
        )
        await repo.record_usage(
            UsageLogRecord(
                provider_id="prv_it_0",
                model_id="mdl_it_0",
                credential_id="cred_it_0",
                category="llm",
                input_tokens=42,
                output_tokens=18,
                cost_cny=0.01,
            )
        )
        await req_session.rollback()

    async with factory() as verify_session:
        usage_rows = (
            (
                await verify_session.execute(
                    select(ModelUsageLogTable).where(ModelUsageLogTable.model_id == "mdl_it_0")
                )
            )
            .scalars()
            .all()
        )
        cred_row = await verify_session.get(ProviderCredentialTable, "cred_it_0")
        assert len(usage_rows) == 1
        assert usage_rows[0].input_tokens == 42
        assert cred_row is not None
        assert cred_row.status == CredentialStatus.COOLDOWN.value

    # 3. 验证 P1-3：计数 list_providers() 真实发往 PG 的 SQL 数量，必须固定 <= 3 条（无 1+3N）
    executed_sql: list[str] = []

    def _before_exec(
        _conn: object,
        _cursor: object,
        statement: str,
        _params: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        executed_sql.append(statement)

    event.listen(pg_engine.sync_engine, "before_cursor_execute", _before_exec)
    try:
        async with factory() as read_session:
            read_repo = SqlAlchemyModelHubRepository(read_session, session_factory=factory)
            provs = await read_repo.list_providers()
            assert len(provs) >= PROVIDER_COUNT
    finally:
        event.remove(pg_engine.sync_engine, "before_cursor_execute", _before_exec)

    assert len(executed_sql) <= MAX_LIST_PROVIDERS_SQL, (
        f"存在 N+1 查询，实际 SQL 条数: {len(executed_sql)}"
    )
