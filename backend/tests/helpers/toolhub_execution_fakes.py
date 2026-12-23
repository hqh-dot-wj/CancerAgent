"""执行侧（ToolhubServiceImpl）测试用的内存数据和替身（docs/design/toolhub-v1.md 第 8 节）。

- World：内存里的工具、操作、绑定、HTTP 凭据、白名单规则。行用 toolhub_admin_seed 的 ORM 行，
  服务地址和凭据按真实的 AAD 加密；
- MemoryExecutionRepo：按 SQL 实现的语义取数（按 agent_id 过滤，操作按 (tool_id, name) 左连接）；
  leaky=True 时故意不按 agent_id 过滤，测执行侧自己的核对；
- FakeSessionFactory：Reader 要的会话工厂，记下开了几次只读会话、提交了几次；
- FakeCaller：McpCaller 的替身，记下每次调用，按顺序给出结果；
- ManualClock：单调时钟，sleep 只拨表不真等；build_harness 按需要装配 ToolhubServiceImpl。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from app.core.config import Settings
from app.core.crypto import EnvelopeCipher
from app.core.telemetry import TelemetryManager
from app.iam.permissions import Level, ResourceType
from app.iam.principal import Principal
from app.toolhub.enums import ReviewStatus, ToolType
from app.toolhub.execution import egress
from app.toolhub.execution.egress import CheckedTarget, TargetChecker
from app.toolhub.execution.rows import (
    BoundOperation,
    BoundTool,
    CallTarget,
    EgressRuleRow,
    HttpCredentialRow,
    canonical_agent_id,
)
from app.toolhub.execution.secrets import SecretColumn, encrypt_secret
from app.toolhub.execution.service_impl import ExecutionOverrides, ToolhubServiceImpl
from app.toolhub.mcp.contracts import McpCallOutcome, McpEndpoint, McpFailure, McpToolCall
from app.toolhub.service import RUN_SKILL_SCRIPT, ToolCallContext, ToolCallResult, ToolhubDeps
from app.toolhub.tables import (
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.toolhub_admin_seed import (
    definition,
    make_binding,
    make_link,
    make_operation,
    make_tool,
)

CIPHER = EnvelopeCipher(active_version=1, key_ring={1: "toolhub-execution-unit-master-key-01"})
AGENT_A = uuid.UUID("0b0f6a52-3d8e-4c1e-9a55-6f1d2a7c0001")
AGENT_B = uuid.UUID("0b0f6a52-3d8e-4c1e-9a55-6f1d2a7c0002")
SERVER_URL = "https://mcp.example.com/mcp?key=server-url-secret-123"
TOKEN = "sk-live-token-abcdef123456"
HTTP_TOKEN = "http-cred-token-987654321"
PUBLIC_IP = "93.184.216.34"
API_ORIGIN = "https://api.example.com:443"
PUBLISHER = Principal(
    user_id="usr_publisher", username="publisher", display_name="发布人", permissions=frozenset()
)


# ---------------------------------------------------------------- 数据


@dataclass
class World:
    tools: dict[str, InstalledToolTable] = field(default_factory=dict)
    operations: list[ToolOperationTable] = field(default_factory=list)
    bindings: dict[str, ToolBindingTable] = field(default_factory=dict)
    links: list[ToolBindingOperationTable] = field(default_factory=list)
    credentials: dict[str, HttpCredentialRow] = field(default_factory=dict)
    rules: list[EgressRuleRow] = field(default_factory=list)
    call_errors: list[tuple[str, str, datetime]] = field(default_factory=list)
    resyncs: list[tuple[str, datetime, int]] = field(default_factory=list)

    def add_tool(
        self, *, url: str = SERVER_URL, secret: str | None = TOKEN, **overrides: Any
    ) -> InstalledToolTable:
        """服务地址、工具级凭据按真实的 AAD 加密；secret 为 None 时没有工具级凭据。"""
        tool = make_tool(**overrides)
        tool.server_url_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_URL, tool.id, url)
        tool.secret_enc = (
            None
            if secret is None
            else encrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool.id, secret)
        )
        tool.secret_hint = None if secret is None else "hint"
        self.tools[tool.id] = tool
        return tool

    def add_operation(
        self,
        tool: InstalledToolTable,
        name: str,
        *,
        status: ReviewStatus = ReviewStatus.APPROVED,
        input_schema: dict[str, Any] | None = None,
        output_schema: dict[str, Any] | None = None,
        description: str = "",
        title: str | None = None,
        **overrides: Any,
    ) -> ToolOperationTable:
        current = definition(
            name,
            title=title,
            description=description,
            input_schema=input_schema,
            output_schema=output_schema,
        )
        row = make_operation(tool, name, status=status, current_definition=current, **overrides)
        self.operations.append(row)
        return row

    def add_binding(
        self,
        tool: InstalledToolTable,
        *,
        agent_id: uuid.UUID = AGENT_A,
        operations: Sequence[str] = (),
        secret: str | None = None,
        **overrides: Any,
    ) -> ToolBindingTable:
        alias = overrides.pop("alias", f"b{len(self.bindings)}")
        binding = make_binding(tool, agent_id, alias, **overrides)
        if secret is not None:
            binding.secret_enc = encrypt_secret(
                CIPHER, SecretColumn.BINDING_CREDENTIAL, binding.id, secret
            )
            binding.secret_hint = "hint"
        self.bindings[binding.id] = binding
        for name in operations:
            self.links.append(make_link(binding, name, f"{alias}_{name}"))
        return binding

    def add_credential(
        self,
        *,
        agent_id: uuid.UUID = AGENT_A,
        kind: str = "bearer",
        secret: str = HTTP_TOKEN,
        header_name: str | None = None,
        allowed_origin: str = API_ORIGIN,
    ) -> HttpCredentialRow:
        credential_id = f"hcr_{uuid.uuid4().hex[:12]}"
        row = HttpCredentialRow(
            id=credential_id,
            agent_id=str(agent_id),
            kind=kind,
            header_name=header_name,
            secret_enc=encrypt_secret(CIPHER, SecretColumn.HTTP_CREDENTIAL, credential_id, secret),
            allowed_origin=allowed_origin,
        )
        self.credentials[credential_id] = row
        return row

    def add_rule(
        self, host: str, *, scheme: str = "https", port: int = 443, path_prefix: str = "/"
    ) -> EgressRuleRow:
        row = EgressRuleRow(
            id=f"egr_{len(self.rules)}",
            scheme=scheme,
            host=host,
            port=port,
            path_prefix=path_prefix,
        )
        self.rules.append(row)
        return row


class MemoryExecutionRepo:
    """ExecutionRepository 的内存实现，语义同 repo/execution.py。"""

    def __init__(self, world: World, *, leaky: bool = False) -> None:
        self._world = world
        self._leaky = leaky

    def _owned(self, owner: object, agent_id: str) -> bool:
        return self._leaky or str(owner) == canonical_agent_id(agent_id)

    def _definition(self, tool_id: str, name: str) -> ToolOperationTable | None:
        rows = self._world.operations
        return next((row for row in rows if row.tool_id == tool_id and row.name == name), None)

    async def load_bindings(self, agent_id: str, binding_ids: Sequence[str]) -> list[BoundTool]:
        found = []
        for binding_id in dict.fromkeys(binding_ids):
            binding = self._world.bindings.get(binding_id)
            if binding is not None and self._owned(binding.agent_id, agent_id):
                found.append(BoundTool(binding, self._world.tools[binding.tool_id]))
        return found

    async def load_binding_operations(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> list[BoundOperation]:
        wanted = set(binding_ids)
        found = []
        for link in sorted(self._world.links, key=lambda row: (row.binding_id, row.operation)):
            binding = self._world.bindings.get(link.binding_id)
            if link.binding_id not in wanted or binding is None:
                continue
            if self._owned(binding.agent_id, agent_id):
                row = self._definition(binding.tool_id, link.operation)
                found.append(
                    BoundOperation(link.binding_id, link.operation, link.function_name, row)
                )
        return found

    async def load_call_target(
        self, agent_id: str, binding_id: str, operation: str
    ) -> CallTarget | None:
        binding = self._world.bindings.get(binding_id)
        if binding is None or not self._owned(binding.agent_id, agent_id):
            return None
        tool = self._world.tools[binding.tool_id]
        row = self._definition(tool.id, operation)
        names = [
            link.function_name
            for link in self._world.links
            if link.binding_id == binding_id and link.operation == operation
        ]
        if tool.type == ToolType.SKILL and row is not None:
            names = [RUN_SKILL_SCRIPT]
        bound = BoundOperation(binding_id, operation, names[0], row) if names else None
        return CallTarget(binding, tool, bound)

    async def load_egress_rules(
        self, scheme: str, hosts: Sequence[str], port: int
    ) -> list[EgressRuleRow]:
        return [
            rule
            for rule in self._world.rules
            if rule.scheme == scheme and rule.port == port and rule.host in hosts
        ]

    async def load_http_credential(
        self, agent_id: str, credential_id: str
    ) -> HttpCredentialRow | None:
        row = self._world.credentials.get(credential_id)
        if row is None or not self._owned(row.agent_id, agent_id):
            return None
        return row

    async def mark_call_error(self, tool_id: str, message: str, at: datetime) -> bool:
        self._world.call_errors.append((tool_id, message, at))
        return tool_id in self._world.tools

    async def mark_resync(self, tool_id: str, at: datetime, cooldown_seconds: int) -> bool:
        self._world.resyncs.append((tool_id, at, cooldown_seconds))
        return tool_id in self._world.tools


# ---------------------------------------------------------------- 替身


class _FakeSession:
    def __init__(self, log: list[str]) -> None:
        self._log = log

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._log.append("close")

    async def connection(self, execution_options: Mapping[str, Any] | None = None) -> None:
        readonly = bool((execution_options or {}).get("postgresql_readonly"))
        self._log.append("readonly" if readonly else "connection")

    async def commit(self) -> None:
        self._log.append("commit")


class FakeSessionFactory:
    def __init__(self) -> None:
        self.log: list[str] = []

    def __call__(self) -> _FakeSession:
        return _FakeSession(self.log)


@dataclass
class FakeGrantStore:
    """发布人对各工具的授权级别；calls 记查了几次。"""

    levels: dict[str, Level] = field(default_factory=dict)
    calls: int = 0

    async def list_max_grant_levels(
        self, resource_type: ResourceType, resource_ids: Collection[str], subjects: Collection[Any]
    ) -> dict[str, Level]:
        self.calls += 1
        return {rid: self.levels[rid] for rid in resource_ids if rid in self.levels}


def succeeded(
    text: str = "ok", data: Mapping[str, Any] | None = None, *, resync: bool = False
) -> McpCallOutcome:
    result = ToolCallResult(
        status="succeeded",
        text=text,
        data=data,
        error_code=None,
        error_message=None,
        elapsed_ms=1,
        truncated=False,
    )
    return McpCallOutcome(result=result, resync=resync)


def failed(
    failure: McpFailure,
    *,
    code: str = "TOOL_FAILED",
    message: str = "服务出错",
    resync: bool = False,
) -> McpCallOutcome:
    status = "timeout" if failure == "timeout" else "failed"
    result = ToolCallResult(
        status=status,
        text="",
        data=None,
        error_code=code,
        error_message=message,
        elapsed_ms=1,
        truncated=False,
    )
    return McpCallOutcome(result=result, failure=failure, resync=resync)


@dataclass
class FakeCaller:
    """按顺序给出 outcomes 里的结果（异常就抛出），用完了返回成功；delay 是真等的秒数。"""

    outcomes: list[McpCallOutcome | BaseException] = field(default_factory=list)
    calls: list[tuple[McpEndpoint, McpToolCall]] = field(default_factory=list)
    delay: float = 0.0

    async def call_tool(self, endpoint: McpEndpoint, call: McpToolCall) -> McpCallOutcome:
        self.calls.append((endpoint, call))
        if self.delay:
            await asyncio.sleep(self.delay)
        item = self.outcomes.pop(0) if self.outcomes else succeeded()
        if isinstance(item, BaseException):
            raise item
        return item


@dataclass
class ManualClock:
    now: float = 1000.0
    slept: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


async def allow_target(url: str, settings: Settings) -> CheckedTarget:
    """只做不解析的检查，主机名一律当作解析到公网 IP。"""
    origin, scheme, host, port = egress.static_check(url, settings)
    return CheckedTarget(
        url=url, origin=origin, scheme=scheme, host=host, port=port, resolved_ips=(PUBLIC_IP,)
    )


def resolving(
    table: Mapping[str, Sequence[str]],
) -> Callable[[str, Settings], Awaitable[CheckedTarget]]:
    """真实的 5.2 检查，DNS 换成查表；表里没有的主机名解析失败。"""

    async def resolve(host: str, _port: int) -> Sequence[str]:
        if host not in table:
            raise OSError("no such host")
        return table[host]

    return TargetChecker(resolver=resolve).check


# ---------------------------------------------------------------- 装配


@dataclass
class Harness:
    service: ToolhubServiceImpl
    world: World
    caller: FakeCaller
    audit: MemoryAuditSink
    clock: ManualClock
    sessions: FakeSessionFactory
    grants: FakeGrantStore

    def ctx(
        self,
        *,
        agent_id: uuid.UUID | str = AGENT_A,
        seconds: float = 30.0,
        key: str = "idem-key-0123456789",
        confirmed: bool = False,
    ) -> ToolCallContext:
        return ToolCallContext(
            run_id="run_1",
            step_id="step_1",
            node_path="tool1",
            call_id="node",
            idempotency_key=key,
            user_id="usr_runner",
            agent_id=str(agent_id),
            agent_version_id="ver_1",
            deadline=self.clock() + seconds,
            confirmed=confirmed,
        )


def build_harness(
    settings: Settings,
    world: World | None = None,
    *,
    caller: FakeCaller | None = None,
    target_check: Callable[[str, Settings], Awaitable[CheckedTarget]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    leaky: bool = False,
    telemetry: TelemetryManager | None = None,
    module_check: bool = False,
    shared_pool: bool = False,
    **overrides: Any,
) -> Harness:
    """overrides 原样交给 ExecutionOverrides（limiter、claims 等）。

    module_check=True 时不替换地址检查，走 egress.check_target_url（测试里 monkeypatch 它）。
    shared_pool=True 时不注入 caller，服务自己取本进程共用的连接池（测试里替换连接池的构造）。
    """
    world = world or World()
    clock = ManualClock()
    sessions = FakeSessionFactory()
    audit = MemoryAuditSink()
    grants = FakeGrantStore()
    caller = caller or FakeCaller()
    deps = ToolhubDeps(
        settings=settings,
        session_factory=sessions,
        cipher=CIPHER,
        grant_store_factory=lambda _session: grants,
        telemetry=telemetry,
    )
    extra = ExecutionOverrides(
        repo_factory=lambda _session: MemoryExecutionRepo(world, leaky=leaky),
        audit=audit,
        target_check=None if module_check else (target_check or allow_target),
        http_transport=transport,
        clock=clock,
        sleep=clock.sleep,
        **overrides,
    )
    service = ToolhubServiceImpl(deps, caller=None if shared_pool else caller, overrides=extra)
    return Harness(service, world, caller, audit, clock, sessions, grants)
