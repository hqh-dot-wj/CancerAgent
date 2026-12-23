"""ToolhubService 的实现（docs/design/toolhub-v1.md 第 8 节，归 B2）。

门面只做装配和分派：
- describe_bindings、check_bindings（8.2、8.3）：一个只读短会话里两条查询，check_bindings 再用同一个
  会话按 batch_allowed_actions 查一次发布人的使用权；组装在 bindings_view.py，能不能调用和描述的
  字段都用绑定接口（画布）的同一套函数；
- call_operation（8.4）：calls.py；限流、并发、熔断在 limits.py，收尾的附带动作在 call_effects.py；
  函数工具到「调用」一步分派到 function_calls.py，从仓库装的函数包分派到 package_calls.py，都经
  functions 连 executor；技能的脚本分派到 skill_scripts.py；
- check_http_target、http_request（8.5、8.6）：http_calls.py；
- run_code（executor-v1.md 8.3）：code_calls.py，经 executor/client.py 连 executor；
- 技能的说明、文件和工作区（store-v1.md 第 10 节）：skill_calls.py；
- 函数工具（executor-v1.md 第 10 节）：functions 是 function_runs.FunctionRunner，和 run_code 共用
  executor 的客户端；install_toolhub_service 把它挂到 app.state.toolhub_functions，后台的试运行、
  analyze、发布经它连 executor。

MCP 调用经 caller（mcp/contracts.py 的 McpCaller）：测试传假的；不传时第一次调用工具才取本进程的
连接池（B1 的 shared_client_pool）。地址检查按模块属性取 egress.check_target_url（B1 的测试
monkeypatch 它也能生效）。ExecutionOverrides 是测试用的替换件，生产装配不传。
限流和去重键用 deps.redis_mgr；没有时退回进程内。技能会话的锁也用它，但没有时不退回：几个 worker
会同时改一个工作区，所以技能的工作区就用不了。aclose 关掉 HTTP 请求节点和 executor 的客户端，用过
本进程共用的 MCP 连接池时一起关掉：api 关停时经 service.close_toolhub_service 调用；worker 不调，
进程退出时由系统回收。runtime 用的假实现在 tests/helpers/toolhub_fakes.py。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.audit import AuditSink, SqlAuditSink
from app.core.config import Settings
from app.core.locking import DistributedLockManager
from app.core.redis import TokenBucketLimiter
from app.iam.principal import Principal
from app.iam.resource_deps import batch_allowed_actions
from app.toolhub.execution import egress
from app.toolhub.execution.bindings_view import (
    BindingFacts,
    binding_issues,
    describe,
    permission_refs,
)
from app.toolhub.execution.call_effects import CallEffects
from app.toolhub.execution.calls import CallRunner
from app.toolhub.execution.code_calls import CodeRunner
from app.toolhub.execution.egress import CheckedTarget
from app.toolhub.execution.function_calls import FunctionCalls
from app.toolhub.execution.function_runs import FunctionRunner
from app.toolhub.execution.http_calls import HttpRunner, TargetCheck
from app.toolhub.execution.limits import CallLimits, ClaimStore
from app.toolhub.execution.metrics import ExecutionMetrics
from app.toolhub.execution.package_calls import PackageFunctionCalls
from app.toolhub.execution.package_reading import PackageReader
from app.toolhub.execution.reading import ExecutionBase, Reader, RepoFactory
from app.toolhub.execution.rows import BoundTool, belongs_to, canonical_agent_id
from app.toolhub.execution.skill_base import SkillBase
from app.toolhub.execution.skill_calls import SkillCalls
from app.toolhub.execution.skill_scripts import SkillScriptCalls
from app.toolhub.executor.client import ExecutorCaller, ExecutorClient
from app.toolhub.mcp.contracts import McpCaller
from app.toolhub.packages.adapters import build_package_ports
from app.toolhub.packages.ports import PackagePorts
from app.toolhub.repo.execution import ExecutionRepo
from app.toolhub.service import (
    BindingIssue,
    CodeCall,
    CodeCallResult,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    SkillDescriptor,
    SkillExport,
    SkillImport,
    SkillInputFile,
    ToolCallContext,
    ToolCallResult,
    ToolhubDeps,
)
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.sessions import SkillSessions, session_retention

__all__ = ["ExecutionOverrides", "ToolhubServiceImpl"]


@dataclass(frozen=True, slots=True)
class ExecutionOverrides:
    """测试用的替换件；不给的按 ToolhubDeps 装配。"""

    repo_factory: RepoFactory | None = None
    audit: AuditSink | None = None
    target_check: TargetCheck | None = None
    http_transport: httpx.AsyncBaseTransport | None = None
    limiter: TokenBucketLimiter | None = None
    claims: ClaimStore | None = None
    locks: DistributedLockManager | None = None  # 技能会话的锁
    clock: Callable[[], float] | None = None
    sleep: Callable[[float], Awaitable[None]] | None = None
    executor: ExecutorCaller | None = None  # 连 executor 的客户端；aclose 时一起关
    packages: PackagePorts | None = None  # 仓库、运行环境和制品


async def _module_target_check(url: str, settings: Settings) -> CheckedTarget:
    """每次按模块属性取 check_target_url：monkeypatch 了它，执行侧也跟着变。"""
    return await egress.check_target_url(url, settings)


def _skill_base(
    deps: ToolhubDeps,
    base: ExecutionBase,
    packages: PackageReader,
    locks: DistributedLockManager | None,
) -> SkillBase:
    if locks is None and deps.redis_mgr is not None:
        locks = deps.redis_mgr.locks
    objects = SkillObjects(deps.storage)
    sessions = SkillSessions(
        deps.session_factory,
        objects=objects,
        locks=locks,
        clock=base.clock,
        retention=session_retention(deps.settings),
    )
    return SkillBase(base, packages, objects, sessions)


def _owned(bound: Sequence[BoundTool], agent_id: str) -> list[BoundTool]:
    """仓储已按 agent_id 过滤；这里再核对一遍。"""
    return [item for item in bound if belongs_to(item.binding.agent_id, agent_id)]


class ToolhubServiceImpl:
    """runtime 和 agent 用的门面：每个方法自己开只读的短会话，不抛业务异常。"""

    def __init__(
        self,
        deps: ToolhubDeps,
        *,
        caller: McpCaller | None = None,
        overrides: ExecutionOverrides | None = None,
    ) -> None:
        extra = overrides or ExecutionOverrides()
        redis = deps.redis_mgr
        clock = extra.clock or time.monotonic
        self._deps = deps
        self._caller = caller
        self._shared_pool = False  # _caller 是本进程共用的连接池：aclose 时一起关
        self._reader = Reader(deps.session_factory, extra.repo_factory or ExecutionRepo)
        base = ExecutionBase(
            deps.settings, deps.cipher, self._reader, ExecutionMetrics(deps.telemetry), clock
        )
        limiter = extra.limiter
        if limiter is None and redis is not None:
            limiter = redis.limiter
        limits = CallLimits(limiter=limiter, clock=clock, sleep=extra.sleep or asyncio.sleep)
        claims = extra.claims
        if claims is None and redis is not None:
            claims = redis.client
        effects = CallEffects(
            reader=self._reader,
            audit=extra.audit or SqlAuditSink(None, session_factory=deps.session_factory),
            metrics=base.metrics,
            limits=limits,
            claims=claims,
            resync_cooldown_seconds=deps.settings.toolhub_resync_cooldown_seconds,
            clock=clock,
        )
        executor = extra.executor or ExecutorClient(deps.settings)
        self._code = CodeRunner(base, executor)
        # 函数工具的调用、试运行、analyze（executor-v1.md 第 10 节）：和 run_code 共用一个客户端
        self.functions = FunctionRunner(base, executor)
        # 装包、执行包要用的外部依赖（store-v1.md 第 7–9 节）
        self.packages = extra.packages or build_package_ports(deps, executor)
        packages = PackageReader(base, self.packages.archives)
        skill = _skill_base(deps, base, packages, extra.locks)
        target_check = extra.target_check or _module_target_check
        self._calls = CallRunner(
            base,
            limits=limits,
            effects=effects,
            target_check=target_check,
            caller=self._mcp,
            functions=FunctionCalls(base, effects=effects, executor=self.functions),
            packages=PackageFunctionCalls(
                base, effects=effects, executor=self.functions, packages=packages
            ),
            skills=SkillScriptCalls(skill, effects=effects, executor=executor),
        )
        self._http = HttpRunner(base, target_check=target_check, transport=extra.http_transport)
        self._skills = SkillCalls(skill)

    def _mcp(self) -> McpCaller:
        if self._caller is None:
            # 在这里导入：只有真的调用工具才加载 MCP SDK 和连接池
            from app.toolhub.mcp.client_pool import shared_client_pool

            self._caller = shared_client_pool(self._deps.settings)
            self._shared_pool = True
        return self._caller

    async def aclose(self) -> None:
        await self._http.aclose()
        await self._code.aclose()
        if self._shared_pool:
            from app.toolhub.mcp.client_pool import close_shared_client_pool

            self._caller, self._shared_pool = None, False
            await close_shared_client_pool()

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        ids = list(dict.fromkeys(binding_ids))
        if not ids or canonical_agent_id(agent_id) is None:
            return {}
        async with self._reader.read() as (_, repo):
            bound = _owned(await repo.load_bindings(agent_id, ids), agent_id)
            owned_ids = [item.binding.id for item in bound]
            operations = await repo.load_binding_operations(agent_id, owned_ids) if bound else []
        return describe(bound, operations)

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        ids = list(dict.fromkeys(binding_id for binding_id, _ in refs))
        if not ids:
            return []
        actions: Mapping[str, frozenset[str]] = {}
        async with self._reader.read() as (session, repo):
            bound = _owned(await repo.load_bindings(agent_id, ids), agent_id)
            owned_ids = [item.binding.id for item in bound]
            operations = await repo.load_binding_operations(agent_id, owned_ids) if bound else []
            tools = permission_refs(bound)
            if tools:
                store = self._deps.grant_store_factory(session)
                actions = await batch_allowed_actions(principal, store, tools)
        facts = BindingFacts(
            bound={item.binding.id: item for item in bound},
            operations={(op.binding_id, op.operation): op for op in operations},
            actions=actions,
        )
        return binding_issues(refs, facts)

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        return await self._calls.call(binding_id, operation, arguments, ctx)

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        return await self._http.check_target(url, agent_id=agent_id, credential_id=credential_id)

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        return await self._http.request(call, ctx)

    async def run_code(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        return await self._code.run(call, ctx)

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        return await self._skills.describe(agent_id, binding_ids)

    async def activate_skill(self, binding_id: str, ctx: ToolCallContext) -> ToolCallResult:
        return await self._skills.activate(binding_id, ctx)

    async def read_skill_file(
        self, binding_id: str, path: str, ctx: ToolCallContext
    ) -> ToolCallResult:
        return await self._skills.read_file(binding_id, path, ctx)

    async def import_skill_files(
        self, files: Sequence[SkillInputFile], ctx: ToolCallContext
    ) -> SkillImport:
        return await self._skills.import_files(files, ctx)

    async def export_skill_files(self, ctx: ToolCallContext) -> SkillExport:
        return await self._skills.export_files(ctx)

    async def release_skill_sessions(self, run_id: str) -> None:
        await self._skills.release(run_id)
