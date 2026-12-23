"""函数工具的取数和调用（docs/design/executor-v1.md 10.1、10.4、10.5，真实 PostgreSQL）。

函数工具、版本、操作、绑定的行直接写库（守住库里的 CHECK 约束），executor 换成 FakeExecutor：
- ExecutionRepo.load_function_version：按 (tool_id, id) 取，版本不属于这个工具时取不到；
- ToolhubServiceImpl 接真实会话工厂：shared、per_binding 两种归属下解密密钥配置、合成配置交给
  executor；失败时 last_call_error 落库，函数回显的密钥已脱敏；版本行被删掉时报 TOOL_UNAVAILABLE。
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.toolhub.enums import AuthKind, CredentialMode, ToolType
from app.toolhub.execution.secrets import (
    SecretColumn,
    encrypt_secret,
    function_secret_hints,
    function_secrets_plaintext,
)
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.executor.redact import MARKER
from app.toolhub.function_tables import ToolFunctionVersionTable
from app.toolhub.repo.execution import ExecutionRepo
from app.toolhub.service import ToolCallContext, ToolhubDeps
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.toolhub_admin_seed import (
    ADMIN_ID,
    definition,
    make_binding,
    make_link,
    make_operation,
    make_tool,
)
from tests.helpers.toolhub_execution_fakes import AGENT_A, CIPHER, FakeGrantStore, allow_target
from tests.helpers.toolhub_function_fakes import (
    CONFIG_SCHEMA,
    DOMAINS,
    INPUT_SCHEMA,
    OPERATION,
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    SOURCE,
    FakeExecutor,
    Reply,
    failed_reply,
    ok_reply,
)

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


def _function_tool(mode: CredentialMode, version_id: str) -> InstalledToolTable:
    tool = make_tool(
        type=ToolType.FUNCTION.value,
        server_origin=None,
        server_url_enc=None,
        server_url_hint=None,
        auth_kind=AuthKind.NONE.value,
        secret_enc=None,
        secret_hint=None,
        credential_mode=mode.value,
        config={},
        secret_hints={},
        current_version_id=version_id,
        required_config=["api_key"],
    )
    if mode == CredentialMode.SHARED:
        tool.config = {"limit": 5}
        _encrypt(tool, SecretColumn.TOOL_CREDENTIAL, SECRET_VALUE)
    return tool


def _encrypt(row: InstalledToolTable | ToolBindingTable, column: SecretColumn, value: str) -> None:
    values = {"api_key": value}
    row.secret_enc = encrypt_secret(CIPHER, column, row.id, function_secrets_plaintext(values))
    row.secret_hints = function_secret_hints(values)


def _version(tool: InstalledToolTable, version_id: str) -> ToolFunctionVersionTable:
    return ToolFunctionVersionTable(
        id=version_id,
        tool_id=tool.id,
        number=1,
        operation=OPERATION,
        description="查一条记录",
        source=SOURCE,
        input_schema=INPUT_SCHEMA,
        output_schema=None,
        config_schema=CONFIG_SCHEMA,
        allowed_domains=list(DOMAINS),
        memory_mb=512,
        side_effect=False,
        source_sha256=hashlib.sha256(SOURCE.encode()).hexdigest(),
        analysis={"found": True},
        note=None,
        created_by=ADMIN_ID,
    )


async def _seed(factory: Factory, mode: CredentialMode) -> dict[str, Any]:
    """发布过的函数工具（一个版本、一个操作）和 AGENT_A 的一个绑定；另一个工具只有一个版本。"""
    version_id = f"fnv_{uuid.uuid4().hex[:12]}"
    tool = _function_tool(mode, version_id)
    version = _version(tool, version_id)
    other_id = f"fnv_{uuid.uuid4().hex[:12]}"
    other = _function_tool(CredentialMode.SHARED, other_id)
    other_version = _version(other, other_id)
    current = definition(OPERATION, input_schema=INPUT_SCHEMA)
    operation = make_operation(tool, OPERATION, current_definition=current)
    binding = make_binding(tool, AGENT_A, "fn")
    if mode == CredentialMode.PER_BINDING:
        binding.config_override = {"limit": 7}
        _encrypt(binding, SecretColumn.BINDING_CREDENTIAL, OTHER_SECRET_VALUE)
    async with factory() as session:
        session.add_all([tool, other])
        await session.flush()
        session.add_all([version, other_version, operation, binding])
        await session.flush()
        session.add(make_link(binding, OPERATION, "fn_lookup"))
        await session.commit()
    return {"tool": tool, "version": version, "other_version": other_version, "binding": binding}


def _service(factory: Factory, settings: Settings, *replies: Reply) -> tuple[Any, FakeExecutor]:
    executor = FakeExecutor(replies=list(replies) or [ok_reply()])
    deps = ToolhubDeps(
        settings=settings,
        session_factory=factory,
        cipher=CIPHER,
        grant_store_factory=lambda _session: FakeGrantStore(),
    )
    extra = ExecutionOverrides(
        audit=MemoryAuditSink(), target_check=allow_target, executor=executor
    )
    return ToolhubServiceImpl(deps, overrides=extra), executor


def _ctx() -> ToolCallContext:
    return ToolCallContext(
        run_id="run_pg",
        step_id="step_1",
        node_path="tool1",
        call_id="node",
        idempotency_key="idem-pg-function-0001",
        user_id="usr_runner",
        agent_id=str(AGENT_A),
        agent_version_id=None,
        deadline=time.monotonic() + 30,
    )


async def test_the_version_is_read_by_tool_and_id(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory, CredentialMode.SHARED)
    tool, version = seeded["tool"], seeded["version"]

    async with pg_session_factory() as session:
        repo = ExecutionRepo(session)
        found = await repo.load_function_version(tool.id, version.id)
        foreign = await repo.load_function_version(tool.id, seeded["other_version"].id)
        missing = await repo.load_function_version(tool.id, "fnv_missing")

    assert found is not None
    assert (found.id, found.tool_id, found.source) == (version.id, tool.id, SOURCE)
    assert found.config_schema == CONFIG_SCHEMA
    assert found.output_schema is None
    assert found.allowed_domains == DOMAINS
    assert found.memory_mb == 512
    assert (foreign, missing) == (None, None)


@pytest.mark.parametrize(
    ("mode", "limit", "secret"),
    [
        (CredentialMode.SHARED, 5, SECRET_VALUE),
        (CredentialMode.PER_BINDING, 7, OTHER_SECRET_VALUE),
    ],
)
async def test_a_call_on_real_sessions_sends_config_and_secrets(
    pg_session_factory: Factory,
    test_settings: Settings,
    mode: CredentialMode,
    limit: int,
    secret: str,
) -> None:
    seeded = await _seed(pg_session_factory, mode)
    service, executor = _service(pg_session_factory, test_settings)
    ctx = _ctx()

    result = await service.call_operation(seeded["binding"].id, OPERATION, {"text": "你好"}, ctx)
    await service.aclose()

    assert result.status == "succeeded"
    assert result.data == {"echo": "你好"}
    (request,) = executor.requests
    assert request.request_id == ctx.idempotency_key
    assert json.loads(request.config_json) == {"region": "cn", "limit": limit}
    assert dict(request.secrets) == {"API_KEY": secret}
    assert tuple(request.allowed_domains) == DOMAINS
    assert request.limits.memory_mb == 512


async def test_a_failure_is_noted_on_the_tool_with_secrets_redacted(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    seeded = await _seed(pg_session_factory, CredentialMode.SHARED)
    tool = seeded["tool"]
    reply = failed_reply("CODE_ERROR", f"bad key {SECRET_VALUE}", error_type="ValueError")
    service, _ = _service(pg_session_factory, test_settings, reply)

    result = await service.call_operation(seeded["binding"].id, OPERATION, {"text": "a"}, _ctx())
    await service.aclose()

    assert result.error_message == f"函数出错：ValueError：bad key {MARKER}"
    async with pg_session_factory() as session:
        row = await session.get(InstalledToolTable, tool.id)
    assert row is not None
    assert row.last_call_error == result.error_message
    assert SECRET_VALUE not in (row.last_call_error or "")


async def test_a_deleted_version_is_unavailable(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    seeded = await _seed(pg_session_factory, CredentialMode.SHARED)
    async with pg_session_factory() as session:
        version_id = seeded["version"].id
        await session.execute(
            delete(ToolFunctionVersionTable).where(ToolFunctionVersionTable.id == version_id)
        )
        await session.commit()
    service, executor = _service(pg_session_factory, test_settings)

    result = await service.call_operation(seeded["binding"].id, OPERATION, {"text": "a"}, _ctx())
    await service.aclose()

    assert (result.status, result.error_code) == ("failed", "TOOL_UNAVAILABLE")
    assert executor.requests == []
