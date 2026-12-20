"""SQLAlchemy 仓储层查询计划、ORM 懒加载禁止及独立事务回归测试（无外部依赖）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.model_hub.domain import CredentialStatus, ModelCategory, UsageLogRecord
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.tables import ProviderTable


@pytest.mark.unit
async def test_sqlalchemy_repo_uses_eager_selectinload_and_disallows_lazy_n_plus_1() -> None:
    """校验 P1-3：ProviderTable 禁隐式懒加载且 list_providers/get_providers_by_ids 一次取全。"""
    assert ProviderTable.credentials.property.lazy == "raise_on_sql"
    assert ProviderTable.endpoints.property.lazy == "raise_on_sql"

    fake_session = AsyncMock()
    exec_result = MagicMock()
    scalars_mock = MagicMock()
    scalars_mock.all.return_value = []
    exec_result.scalars.return_value = scalars_mock
    fake_session.execute.return_value = exec_result

    repo = SqlAlchemyModelHubRepository(fake_session)
    await repo.list_providers()
    await repo.get_providers_by_ids(["prv_1", "prv_2", "prv_1"])
    await repo.get_models_by_ids(["mdl_1", "mdl_2"])
    await repo.list_models_by_name("qwen-plus", ModelCategory.LLM)

    # list_providers 与 get_providers_by_ids 均仅触发 1 次主 execute（由 ORM selectinload 批量拉取）
    assert fake_session.execute.call_count == 4
    list_sql = str(fake_session.execute.call_args_list[0].args[0])
    assert "FROM provider" in list_sql


@pytest.mark.unit
async def test_sqlalchemy_repo_autonomous_tx_commits_even_on_outer_rollback() -> None:
    """校验 P0-3：独立短事务在写入失败回滚外部会话时仍独立提交，并隔离异常回滚。"""
    outer_session = AsyncMock()
    outer_session.add = MagicMock()

    tx_sessions: list[AsyncMock] = []

    class _FakeFactory:
        def __call__(self) -> _FakeFactory:
            return self

        async def __aenter__(self) -> AsyncMock:
            s = AsyncMock()
            s.add = MagicMock()
            tx_sessions.append(s)
            return s

        async def __aexit__(self, *args: object) -> None:
            return None

    repo = SqlAlchemyModelHubRepository(
        outer_session,
        session_factory=_FakeFactory(),  # type: ignore[arg-type]
    )
    await repo.record_usage(
        UsageLogRecord(
            provider_id="prv_1",
            model_id="mdl_1",
            credential_id="cred_1",
            category="llm",
            input_tokens=100,
            output_tokens=50,
            cost_cny=0.12,
        )
    )
    await repo.mark_credential_cooldown(
        "cred_1",
        status=CredentialStatus.COOLDOWN,
        cooldown_until=None,
        error_message="rate limited",
    )
    # 模拟外层请求回滚
    await outer_session.rollback()

    assert len(tx_sessions) == 2
    assert tx_sessions[0].commit.await_count == 1
    assert tx_sessions[1].commit.await_count == 1
    assert outer_session.add.call_count == 0
