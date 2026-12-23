"""从仓库装的包的取数和调用（docs/design/store-v1.md 7.1、第 9 节，真实 PostgreSQL）。

工具、操作、版本、绑定的行直接写库（守住库里的 CHECK 约束），制品放内存版的对象存储，executor 换成
FakeExecutor：
- ToolhubServiceImpl 接真实会话工厂：shared、per_binding 两种归属下都能调通；制品被换掉时报
  TOOL_UNAVAILABLE，last_call_error 落库；
- ExecutionRepo.load_package_version 按版本号找，被吊销的也给出；
- ExecutionRepo.load_call_target：技能没有 tool_binding_operation 行，脚本照样算在绑定里。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.toolhub.enums import CredentialMode, PackageVersionStatus, ToolStatus, ToolType
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.repo.execution import ExecutionRepo
from app.toolhub.service import RUN_SKILL_SCRIPT, ToolCallContext, ToolCallResult, ToolhubDeps
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.agentpkg import (
    SamplePackage,
    config_schema,
    flip_byte,
    function_package,
    skill_package,
)
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.toolhub_admin_seed import make_binding, make_link
from tests.helpers.toolhub_execution_fakes import AGENT_A, CIPHER, FakeGrantStore, allow_target
from tests.helpers.toolhub_function_fakes import (
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    FakeExecutor,
    ok_reply,
    set_secrets,
)
from tests.helpers.toolhub_package_fakes import installed_rows

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Seeded:
    tool: InstalledToolTable
    version: ToolPackageVersionTable
    binding: ToolBindingTable
    storage: FakeObjectStorage


async def _seed(
    factory: Factory, package: SamplePackage, mode: CredentialMode = CredentialMode.SHARED
) -> Seeded:
    """装好并启用的包和 AGENT_A 的一个绑定：函数包启用全部操作，技能没有操作的行。"""
    shared = mode == CredentialMode.SHARED
    secrets = {"api_key": SECRET_VALUE} if shared and "config" in package.manifest else None
    rows = installed_rows(
        package, config={"limit": 5} if shared else None, secrets=secrets, mode=mode
    )
    binding = make_binding(rows.tool, AGENT_A, "pkg")
    if not shared:
        binding.config_override = {"limit": 7}
        set_secrets(binding, {"api_key": OTHER_SECRET_VALUE})
    names = [] if rows.tool.type == ToolType.SKILL else [row.name for row in rows.operations]
    async with factory() as session:
        session.add(rows.tool)
        await session.flush()
        session.add_all([*rows.operations, rows.version, binding])
        await session.flush()
        session.add_all([make_link(binding, name, f"pkg_{name}") for name in names])
        await session.commit()
    storage = FakeObjectStorage()
    storage.upload(rows.version.object_key, package.data)
    return Seeded(rows.tool, rows.version, binding, storage)


async def _call(
    factory: Factory, settings: Settings, seeded: Seeded, name: str, arguments: dict[str, Any]
) -> tuple[ToolCallResult, FakeExecutor]:
    executor = FakeExecutor(replies=[ok_reply({"count": 2})])
    deps = ToolhubDeps(
        settings=settings,
        session_factory=factory,
        cipher=CIPHER,
        grant_store_factory=lambda _session: FakeGrantStore(),
        storage=seeded.storage,
    )
    extra = ExecutionOverrides(
        audit=MemoryAuditSink(), target_check=allow_target, executor=executor
    )
    service = ToolhubServiceImpl(deps, overrides=extra)
    ctx = ToolCallContext(
        run_id="run_pg",
        step_id="step_1",
        node_path="tool1",
        call_id="node",
        idempotency_key="idem-pg-package-0001",
        user_id="usr_runner",
        agent_id=str(AGENT_A),
        agent_version_id=None,
        deadline=time.monotonic() + 120,
    )
    result = await service.call_operation(seeded.binding.id, name, arguments, ctx)
    await service.aclose()
    return result, executor


@pytest.mark.parametrize(
    ("mode", "limit", "secret"),
    [
        (CredentialMode.SHARED, 5, SECRET_VALUE),
        (CredentialMode.PER_BINDING, 7, OTHER_SECRET_VALUE),
    ],
)
async def test_an_installed_package_is_called(
    pg_session_factory: Factory,
    test_settings: Settings,
    mode: CredentialMode,
    limit: int,
    secret: str,
) -> None:
    package = function_package(config=config_schema(), permissions={"network": ["api.example.com"]})
    seeded = await _seed(pg_session_factory, package, mode)

    result, executor = await _call(
        pg_session_factory, test_settings, seeded, "count_words", {"text": "你好"}
    )

    assert (result.status, result.data) == ("succeeded", {"count": 2})
    (request,) = executor.requests
    assert (request.package, request.package_sha256) == (package.data, package.sha256)
    assert request.entry == "text_tools.count_words:count_words"
    assert list(request.allowed_domains) == ["api.example.com"]
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (30_000, 256)
    assert json.loads(request.config_json) == {"region": "cn", "limit": limit}
    assert dict(request.secrets) == {"API_KEY": secret}


async def test_a_changed_archive_is_noted_on_the_tool(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    package = function_package()
    seeded = await _seed(pg_session_factory, package)
    seeded.storage.upload(seeded.version.object_key, flip_byte(package.data))

    result, executor = await _call(
        pg_session_factory, test_settings, seeded, "count_words", {"text": "a"}
    )

    assert (result.status, result.error_code) == ("failed", "TOOL_UNAVAILABLE")
    assert executor.requests == []
    async with pg_session_factory() as session:
        row = await session.get(InstalledToolTable, seeded.tool.id)
    assert row is not None
    assert row.last_call_error == result.error_message


async def test_a_revoked_version_is_still_the_current_one(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    package = function_package()
    seeded = await _seed(pg_session_factory, package)
    async with pg_session_factory() as session:
        tool = await session.get(InstalledToolTable, seeded.tool.id)
        version = await session.get(ToolPackageVersionTable, seeded.version.id)
        assert tool is not None and version is not None
        tool.status = ToolStatus.REVOKED.value
        version.status = PackageVersionStatus.REVOKED.value
        await session.commit()

    async with pg_session_factory() as session:
        repo = ExecutionRepo(session)
        found = await repo.load_package_version(seeded.tool.id, package.version)
        missing = await repo.load_package_version(seeded.tool.id, "9.9.9")
    result, executor = await _call(
        pg_session_factory, test_settings, seeded, "count_words", {"text": "a"}
    )

    assert found is not None
    assert (found.id, found.sha256, found.object_key) == (
        seeded.version.id,
        package.sha256,
        seeded.version.object_key,
    )
    assert (found.manifest, found.permissions) == (package.manifest, package.permissions)
    assert missing is None
    assert result.error_code == "REPUBLISH_REQUIRED"
    assert executor.requests == []


async def test_the_scripts_of_a_skill_belong_to_the_binding(pg_session_factory: Factory) -> None:
    seeded = await _seed(pg_session_factory, skill_package())

    async with pg_session_factory() as session:
        repo = ExecutionRepo(session)
        script = await repo.load_call_target(str(AGENT_A), seeded.binding.id, "check_video")
        unknown = await repo.load_call_target(str(AGENT_A), seeded.binding.id, "no_such_script")

    assert script is not None and script.bound is not None
    assert (script.bound.operation, script.bound.function_name) == ("check_video", RUN_SKILL_SCRIPT)
    assert unknown is not None and unknown.bound is None
