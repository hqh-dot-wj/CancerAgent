"""函数工具（docs/design/executor-v1.md 第 10 节）调用测试用的内存数据和替身，归 P3。

- FunctionWorld：World 加上函数工具的版本。内存里的 ORM 行不会套列的默认值（默认值只在 INSERT 时
  生效），add_function_tool、add_function_binding 把函数工具要的列都按库里的约束填上，密钥配置按
  真实的 AAD 加密；
- FunctionRepo：MemoryExecutionRepo 加 load_function_version，语义同 repo/execution.py；
- FakeExecutor：ExecutorCaller 的替身，记下每个请求，按顺序给回复，用完了重复最后一个；回复是
  异常时抛出去（测取消）；可以让时钟走一段；
- build_function_harness：同 build_harness，仓储换成 FunctionRepo，executor 换成 FakeExecutor
  （build_harness 自己传 repo_factory，换不掉）。从仓库装的包见 toolhub_package_fakes.py。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings
from app.core.storage import S3StorageClient
from app.core.telemetry import TelemetryManager
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_STATUS_FAILED,
    EXECUTION_STATUS_SUCCEEDED,
    ExecuteRequest,
    ExecuteResponse,
    ListRuntimesResponse,
    StreamPreview,
)
from app.toolhub.enums import AuthKind, CredentialMode, ToolType
from app.toolhub.execution.rows import FunctionVersionRow
from app.toolhub.execution.secrets import (
    SecretColumn,
    encrypt_secret,
    function_secret_hints,
    function_secrets_plaintext,
)
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.executor.client import ExecutorReply, RuntimesReply
from app.toolhub.function_rules import required_config_names
from app.toolhub.service import ToolhubDeps
from app.toolhub.tables import InstalledToolTable, ToolBindingTable, ToolOperationTable
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.toolhub_execution_fakes import (
    AGENT_A,
    CIPHER,
    FakeCaller,
    FakeGrantStore,
    FakeSessionFactory,
    Harness,
    ManualClock,
    MemoryExecutionRepo,
    World,
    allow_target,
)

SECRET_VALUE = "test-secret-value-01"
OTHER_SECRET_VALUE = "test-secret-value-02"
OPERATION = "lookup"
SOURCE = "def main(text: str, ctx) -> dict:\n    return {'echo': text}\n"
INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
}
# region 有默认值、limit 没有、api_key 是密钥（x-secret）且必填
CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "region": {"type": "string", "default": "cn"},
        "limit": {"type": "integer"},
        "api_key": {"type": "string", "x-secret": True},
    },
    "required": ["api_key"],
}
DOMAINS = ("api.example.com", "*.example.org")


def ok_reply(output: Mapping[str, Any] | None = None, **fields: Any) -> ExecuteResponse:
    """成功的回复；fields 原样放进 ExecuteResponse（stdout、duration_ms 等）。"""
    raw = json.dumps(dict(output if output is not None else {"echo": "你好"}), ensure_ascii=False)
    values: dict[str, Any] = {"status": EXECUTION_STATUS_SUCCEEDED, "output_json": raw.encode()}
    return ExecuteResponse(**(values | fields))


def failed_reply(code: str, message: str = "", **fields: Any) -> ExecuteResponse:
    values: dict[str, Any] = {
        "status": EXECUTION_STATUS_FAILED,
        "error_code": code,
        "error_message": message,
    }
    return ExecuteResponse(**(values | fields))


def stream(text: str, *, truncated: bool = False) -> StreamPreview:
    return StreamPreview(text=text, truncated=truncated, total_bytes=len(text.encode()))


@dataclass
class FunctionWorld(World):
    versions: dict[str, FunctionVersionRow] = field(default_factory=dict)
    version_loads: list[tuple[str, str]] = field(default_factory=list)  # 每次取当前版本记一条

    def add_version(
        self,
        tool: InstalledToolTable,
        *,
        config_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        **overrides: Any,
    ) -> FunctionVersionRow:
        """一个版本，并设成工具的当前版本；required_config 随之更新（同发布）。"""
        schema = dict(CONFIG_SCHEMA if config_schema is None else config_schema)
        values: dict[str, Any] = {
            "id": f"fnv_{uuid.uuid4().hex[:12]}",
            "tool_id": tool.id,
            "source": SOURCE,
            "config_schema": schema,
            "output_schema": output_schema,
            "allowed_domains": DOMAINS,
            "memory_mb": 512,
        }
        version = FunctionVersionRow(**(values | overrides))
        self.versions[version.id] = version
        tool.current_version_id = version.id
        tool.required_config = required_config_names(schema)
        return version

    def add_function_tool(
        self,
        *,
        config: Mapping[str, Any] | None = None,
        secrets: Mapping[str, str] | None = None,
        mode: CredentialMode = CredentialMode.SHARED,
        config_schema: Mapping[str, Any] | None = None,
        output_schema: Mapping[str, Any] | None = None,
        **overrides: Any,
    ) -> tuple[InstalledToolTable, ToolOperationTable, FunctionVersionRow]:
        """发布过的函数工具和它唯一的操作。shared 时 config、secrets 存在工具上；per_binding 时
        工具上为空，交给 add_function_binding。secrets 不给时用 {"api_key": SECRET_VALUE}。"""
        tool = self.add_tool(secret=None, **(function_columns(mode) | overrides))
        tool.server_url_enc = None
        if mode == CredentialMode.SHARED:
            tool.config = dict(config if config is not None else {"limit": 5})
            set_secrets(tool, {"api_key": SECRET_VALUE} if secrets is None else secrets)
        version = self.add_version(tool, config_schema=config_schema, output_schema=output_schema)
        operation = self.add_operation(tool, OPERATION, input_schema=INPUT_SCHEMA)
        return tool, operation, version

    def add_function_binding(
        self,
        tool: InstalledToolTable,
        *,
        config: Mapping[str, Any] | None = None,
        secrets: Mapping[str, str] | None = None,
        agent_id: uuid.UUID = AGENT_A,
        **overrides: Any,
    ) -> ToolBindingTable:
        """per_binding 的工具，config、secrets 存在绑定上；shared 的工具两者都不填。"""
        binding = self.add_binding(tool, agent_id=agent_id, operations=[OPERATION], **overrides)
        binding.secret_hints = {}
        if tool.credential_mode == CredentialMode.PER_BINDING:
            binding.config_override = dict(config if config is not None else {"limit": 7})
            set_secrets(binding, {"api_key": OTHER_SECRET_VALUE} if secrets is None else secrets)
        return binding


def function_columns(mode: CredentialMode) -> dict[str, Any]:
    """函数工具在 installed_tool 上的列（_FUNCTION_TOOL_CHECK）；没发布时的样子。"""
    return {
        "type": ToolType.FUNCTION.value,
        "server_origin": None,
        "server_url_hint": None,
        "auth_kind": AuthKind.NONE.value,
        "credential_mode": mode.value,
        "protocol_version": None,
        "config": {},
        "secret_hints": {},
        "current_version_id": None,
        "required_config": [],
    }


def set_secrets(owner: InstalledToolTable | ToolBindingTable, values: Mapping[str, str]) -> None:
    """密钥配置按真实的 AAD 加密；全部清空时不加密（同后台）。"""
    owner.secret_hint = None
    if not values:
        owner.secret_enc, owner.secret_hints = None, {}
        return
    is_tool = isinstance(owner, InstalledToolTable)
    column = SecretColumn.TOOL_CREDENTIAL if is_tool else SecretColumn.BINDING_CREDENTIAL
    plaintext = function_secrets_plaintext(values)
    owner.secret_enc = encrypt_secret(CIPHER, column, owner.id, plaintext)
    owner.secret_hints = function_secret_hints(values)


class FunctionRepo(MemoryExecutionRepo):
    """加上 load_function_version：版本要属于这个工具。"""

    def __init__(self, world: FunctionWorld) -> None:
        super().__init__(world)
        self._functions = world

    async def load_function_version(
        self, tool_id: str, version_id: str
    ) -> FunctionVersionRow | None:
        self._functions.version_loads.append((tool_id, version_id))
        version = self._functions.versions.get(version_id)
        return version if version is not None and version.tool_id == tool_id else None


type Reply = ExecutorReply | BaseException


@dataclass
class FakeExecutor:
    """ExecutorCaller 的替身：按顺序给回复，用完了重复最后一个；takes 秒拨一次时钟。"""

    replies: list[Reply] = field(default_factory=lambda: [ok_reply()])
    runtimes: RuntimesReply = field(default_factory=ListRuntimesResponse)
    clock: ManualClock | None = None
    takes: float = 0.0
    requests: list[ExecuteRequest] = field(default_factory=list)
    closed: int = 0

    async def execute(self, request: ExecuteRequest) -> ExecutorReply:
        self.requests.append(request)
        if self.clock is not None:
            self.clock.advance(self.takes)
        reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    async def list_runtimes(self) -> RuntimesReply:
        return self.runtimes

    async def aclose(self) -> None:
        self.closed += 1


@dataclass
class FunctionHarness:
    harness: Harness
    world: FunctionWorld
    executor: FakeExecutor


def build_function_harness(
    settings: Settings,
    world: FunctionWorld | None = None,
    *replies: Reply,
    telemetry: TelemetryManager | None = None,
    repo: Callable[[Any], FunctionRepo] = FunctionRepo,
    storage: S3StorageClient | None = None,
    **overrides: Any,
) -> FunctionHarness:
    """repo 按 world 造仓储；overrides 原样交给 ExecutionOverrides（limiter、claims 等）。"""
    world = world or FunctionWorld()
    clock = ManualClock()
    sessions = FakeSessionFactory()
    audit = MemoryAuditSink()
    grants = FakeGrantStore()
    caller = FakeCaller()
    executor = FakeExecutor(replies=list(replies) or [ok_reply()], clock=clock)
    deps = ToolhubDeps(
        settings=settings,
        session_factory=sessions,
        cipher=CIPHER,
        grant_store_factory=lambda _session: grants,
        telemetry=telemetry,
        storage=storage,
    )
    extra = ExecutionOverrides(
        repo_factory=lambda _session: repo(world),
        audit=audit,
        target_check=allow_target,
        clock=clock,
        sleep=clock.sleep,
        executor=executor,
        **overrides,
    )
    service = ToolhubServiceImpl(deps, caller=caller, overrides=extra)
    harness = Harness(service, world, caller, audit, clock, sessions, grants)
    return FunctionHarness(harness, world, executor)
