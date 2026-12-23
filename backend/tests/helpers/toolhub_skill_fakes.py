"""技能在真实库上的测试共用的替身（docs/design/store-v1.md 第 10 节）。包用 agentpkg.py 造。

- ScriptExecutor：ExecutorCaller 的替身。请求里的快照解开，交给 script 改，改完打包、比出变化；和
  真的 executor 一样，什么都没变时不带快照，tmp 下的不留；
- StallingStorage：东西写进去了却不回应的对象存储，测写到一半被取消、超时；
- LateStorage：调用方被取消了，上传还在线程里接着做，晚一点才写进去；
- seed_skill：装好的技能包和一个绑定写进库；
- skill_rig：接真实会话工厂的 ToolhubServiceImpl。对象存储是内存版，会话的锁用 FakeAsyncRedis，审计
  记在内存里。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.locking import DistributedLockManager
from app.core.storage import StoredObjectInfo, skill_workspace_prefix, skill_workspace_seq
from app.core.telemetry import TelemetryManager
from app.core.transport.generated.executor.v1.executor_pb2 import (
    ExecuteRequest,
    ExecuteResponse,
    ListRuntimesResponse,
    WorkspaceChange,
)
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.executor.client import ExecutorReply, RuntimesReply
from app.toolhub.executor.errors import ExecutorFailure
from app.toolhub.service import ToolCallContext, ToolCallResult, ToolhubDeps
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.skills.snapshot import Workspace, pack, unpack
from app.toolhub.tables import ToolBindingTable
from tests.conftest import FakeAsyncRedis
from tests.helpers.agentpkg import SamplePackage, skill_package
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.toolhub_admin_seed import make_binding
from tests.helpers.toolhub_execution_fakes import AGENT_A, CIPHER, FakeGrantStore, allow_target
from tests.helpers.toolhub_function_fakes import ok_reply, set_secrets
from tests.helpers.toolhub_package_support import InstalledPackage, installed_package

type Factory = async_sessionmaker[AsyncSession]
type Script = Callable[
    [ExecuteRequest, Workspace], Awaitable[ExecutorReply | Mapping[str, Any] | None]
]

RUN = "run_1"
SESSION = "step_1-1"


# ---------------------------------------------------------------- executor


async def do_nothing(_request: ExecuteRequest, _workspace: Workspace) -> None:
    """什么都不改的脚本。"""


def _changes(before: Workspace, after: Workspace) -> list[WorkspaceChange]:
    changes = []
    for path in sorted(before.files.keys() | after.files.keys()):
        old, new = before.files.get(path), after.files.get(path)
        if old == new:
            continue
        kind = "deleted" if new is None else "added" if old is None else "modified"
        changes.append(WorkspaceChange(path=path, size=len(new or b""), kind=kind))
    return changes


@dataclass
class ScriptExecutor:
    """script 拿到请求和解开的工作区，直接改工作区，返回要改的响应字段；返回整个响应时原样交回。"""

    script: Script = do_nothing
    requests: list[ExecuteRequest] = field(default_factory=list)
    closed: int = 0

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        self.requests.append(request)
        workspace = unpack(request.workspace)
        before = workspace.without_tmp()
        answer = await self.script(request, workspace)
        if isinstance(answer, ExecuteResponse | ExecutorFailure):
            return answer
        after = workspace.without_tmp()
        data = b"" if after == before else pack(after)
        fields = {"workspace": data, "changes": _changes(before, after), **(answer or {})}
        return ok_reply({}, **fields)

    async def list_runtimes(self) -> RuntimesReply:
        return ListRuntimesResponse()

    async def aclose(self) -> None:
        self.closed += 1


# ---------------------------------------------------------------- 对象存储


@dataclass
class StallingStorage(FakeObjectStorage):
    """从第 stall_from 次写开始，东西写进去了，但一直不回应；这时 stalled 放行。"""

    stall_from: int = 1
    writes: int = 0
    stalled: asyncio.Event = field(default_factory=asyncio.Event)

    async def put_bytes(self, key: str, data: bytes, **options: Any) -> StoredObjectInfo:
        stored = await super().put_bytes(key, data, **options)
        self.writes += 1
        if self.writes >= self.stall_from:
            self.stalled.set()
            await asyncio.Event().wait()
        return stored


@dataclass
class LateStorage(FakeObjectStorage):
    """第一次写没有回应，也没有写进去；调用方放弃以后，finish 才把它写完。"""

    late: tuple[str, bytes] | None = None
    stalled: asyncio.Event = field(default_factory=asyncio.Event)

    async def put_bytes(self, key: str, data: bytes, **options: Any) -> StoredObjectInfo:
        if self.late is None:
            self.late = (key, data)
            self.stalled.set()
            await asyncio.Event().wait()
        return await super().put_bytes(key, data, **options)

    def finish(self) -> str:
        assert self.late is not None
        self.upload(*self.late)
        return self.late[0]


# ---------------------------------------------------------------- 库里的数据


@dataclass(frozen=True)
class SeededSkill:
    package: SamplePackage
    installed: InstalledPackage
    binding: ToolBindingTable


async def seed_skill(
    factory: Factory,
    storage: FakeObjectStorage | None,
    package: SamplePackage | None = None,
    *,
    alias: str = "publisher",
    agent_id: uuid.UUID = AGENT_A,
    secrets: Mapping[str, str] | None = None,
    mode: CredentialMode = CredentialMode.SHARED,
    **columns: Any,
) -> SeededSkill:
    """secrets 按 mode 存在工具上或绑定上；columns 覆盖工具的列。"""
    package = package or skill_package()
    installed = installed_package(package, credential_mode=mode.value, **columns)
    binding = make_binding(installed.tool, agent_id, alias)
    set_secrets(binding if mode == CredentialMode.PER_BINDING else installed.tool, secrets or {})
    async with factory() as session:
        session.add(installed.tool)
        await session.flush()
        session.add_all([*installed.rows, binding])
        await session.commit()
    if storage is not None:
        storage.upload(installed.version.object_key, package.data)
    return SeededSkill(package, installed, binding)


# ---------------------------------------------------------------- 服务


@dataclass
class SkillRig:
    factory: Factory
    service: ToolhubServiceImpl
    skill: SeededSkill
    storage: FakeObjectStorage
    executor: ScriptExecutor
    audit: MemoryAuditSink
    locks: DistributedLockManager | None

    @property
    def binding_id(self) -> str:
        return self.skill.binding.id

    def ctx(
        self,
        *,
        session_key: str = SESSION,
        run_id: str = RUN,
        agent_id: uuid.UUID = AGENT_A,
        seconds: float = 60.0,
        confirmed: bool = False,
    ) -> ToolCallContext:
        return ToolCallContext(
            run_id=run_id,
            step_id="step_1",
            node_path="agent1",
            call_id="call_1",
            idempotency_key="idem-pg-skill-0001",
            user_id="usr_runner",
            agent_id=str(agent_id),
            agent_version_id=None,
            deadline=time.monotonic() + seconds,
            session_key=session_key,
            confirmed=confirmed,
        )

    async def run(
        self,
        script: str = "check_video",
        *,
        args: Sequence[str] = (),
        files: Mapping[str, str] | None = None,
        ctx: ToolCallContext | None = None,
    ) -> ToolCallResult:
        """没给 ctx 时：publish 有副作用，按用户批准过的调。"""
        arguments = {"args": list(args), "files": dict(files or {})}
        ctx = ctx or self.ctx(confirmed=script == "publish")
        return await self.service.call_operation(self.binding_id, script, arguments, ctx)

    async def activate(self) -> ToolCallResult:
        return await self.service.activate_skill(self.binding_id, self.ctx())

    async def read(self, path: str, *, ctx: ToolCallContext | None = None) -> ToolCallResult:
        return await self.service.read_skill_file(self.binding_id, path, ctx or self.ctx())

    async def row(self, session_key: str = SESSION) -> SkillWorkspaceTable | None:
        async with self.factory() as session:
            return await session.get(SkillWorkspaceTable, session_key)

    async def saved(self, session_key: str = SESSION) -> Workspace:
        """库里记着的最新的一份快照。"""
        row = await self.row(session_key)
        return Workspace() if row is None else unpack(self.storage.objects[row.object_key].data)

    def keys(self, prefix: str = "runs/") -> list[str]:
        """对象存储里属于运行的对象。"""
        return sorted(key for key in self.storage.objects if key.startswith(prefix))

    def snapshots(self, session_key: str = SESSION, run_id: str = RUN) -> list[int | None]:
        """对象存储里这个会话的快照，按序号列。"""
        keys = self.keys(skill_workspace_prefix(run_id, session_key))
        return [skill_workspace_seq(key) for key in keys]


@asynccontextmanager
async def skill_rig(
    factory: Factory,
    settings: Settings,
    script: Script = do_nothing,
    *,
    storage: FakeObjectStorage | None = None,
    with_storage: bool = True,
    with_locks: bool = True,
    telemetry: TelemetryManager | None = None,
    **seed: Any,
) -> AsyncIterator[SkillRig]:
    """seed 同 seed_skill。with_storage、with_locks 为 False 是没有配对象存储、Redis。"""
    storage = storage or FakeObjectStorage()
    skill = await seed_skill(factory, storage, **seed)
    locks = DistributedLockManager(FakeAsyncRedis()) if with_locks else None
    executor, audit = ScriptExecutor(script), MemoryAuditSink()
    deps = ToolhubDeps(
        settings=settings,
        session_factory=factory,
        cipher=CIPHER,
        grant_store_factory=lambda _session: FakeGrantStore(),
        telemetry=telemetry,
        storage=storage if with_storage else None,
    )
    extra = ExecutionOverrides(
        audit=audit, target_check=allow_target, executor=executor, locks=locks
    )
    service = ToolhubServiceImpl(deps, overrides=extra)
    try:
        yield SkillRig(factory, service, skill, storage, executor, audit, locks)
    finally:
        await service.aclose()
