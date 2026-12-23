"""智能体节点的工具：函数列表和一轮回复里的工具调用（agent-v1.md 第 7、15.1 节，架构文档 9.4）。

- 函数列表：config.tool_binding_ids 里、快照 bindings 里记下、现在 describe_bindings 也给出的操作；
  名字用快照里的 function_name，说明和参数结构用复核过的定义。搭建者从绑定里去掉的操作不算失败，
  模型少一个函数（第 7 节）；配置里的绑定快照里没有时节点失败（TOOL_UNAVAILABLE，第 26 节）。
  没绑工具时列表为空，不调 toolhub。
- 一轮回复里的调用按模型给的顺序处理：没提供的函数照旧交回「调用失败」，不发事件、不记详情；
  参数不是 JSON 对象的、有存不下的字符的（arguments.py）、要确认但不合输入结构的作为
  TOOL_ARGUMENTS_INVALID 交回，不请用户确认；不需要确认的逐个执行；需要确认的等这一轮其余的调用都
  跑完，再各记一项待处理项，整轮一起暂停。这样中途有调用让节点失败时，不会留下发了 tool.call 却永远
  没有结果的待确认调用。恢复后按顺序执行批准了的，拒绝、确认超时的作为结果交回。交回模型的结果按
  模型给的顺序排。
- 本来不用确认、调的时候 toolhub 说要先确认的（函数列表取出来以后定义变了），同样留到这一轮最后：
  重新取一次描述，再查一遍参数；tool.call 已经发过，不再发。
- TOOL_UNAVAILABLE、REPUBLISH_REQUIRED、HTTP_TARGET_NOT_ALLOWED 让节点失败，
  其余失败作为结果交回模型。
- call_id 用模型给的调用 id。有的模型不给 id，适配器每轮都从 call_0 编起：空的、和这个节点里
  已有的重复的加「#序号」，免得幂等键撞上、tool.call 和 tool.result 配错对；
  交回模型的结果仍对上模型给的 id。
- 智能体工具（M2.4，见 agent_tools.py）和操作排在同一张函数表里，名字不会重（操作的都带 __）。
  按顺序处理到它时跑一个子运行，不请用户确认；结果先记进详情，再把子运行的用量计入这个步骤
  （CallLog 的合计）和整次运行，超了 token 上限让节点失败。
- 技能的三个函数在 skill_turn.py 里接上（agent-loop/2）：跑脚本和操作走同一条路。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from app.model_hub.domain import CanonicalMessage, ToolCallPart, ToolSpec
from app.runtime.engine.context import NodeContext, NodeExecutionError, Resolution, StepUsage
from app.runtime.engine.events import ToolConfirmationItem
from app.runtime.enums import RunErrorCode
from app.runtime.harness.agent_tools import AgentFunction, AgentToolCall, call_agent_tool
from app.runtime.harness.arguments import parse_arguments
from app.runtime.harness.calls import CallLog
from app.runtime.harness.loop_state import PendingCall, TurnSlot
from app.runtime.harness.prompting import tool_result_message
from app.runtime.tool_calls import (
    CallOutcome,
    ConfirmationRequiredError,
    Invocation,
    ToolTarget,
    announce,
    argument_problem,
    find_target,
    invalid_arguments,
    invoke,
    is_approved,
    match_resolutions,
    pending_tool,
    record,
    reject,
    replan,
    target_of,
)

__all__ = [
    "NO_FUNCTIONS",
    "DeferredCall",
    "FunctionTable",
    "ToolTurn",
    "TurnResult",
    "load_functions",
    "result_message",
    "unknown_function_result",
]

FALLBACK_CALL_ID = "call"
CALL_ID_SUFFIX = "#"


def _no_agents() -> Mapping[str, AgentFunction]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True)
class FunctionTable:
    """给模型的函数：函数名 → 操作；agents 是智能体工具，排在操作后面。"""

    targets: Mapping[str, ToolTarget]
    agents: Mapping[str, AgentFunction] = field(default_factory=_no_agents)

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        operations = tuple(
            ToolSpec(
                name=name,
                description=target.descriptor.description or target.descriptor.title,
                input_schema=dict(target.descriptor.input_schema),
            )
            for name, target in self.targets.items()
        )
        return (*operations, *(function.spec for function in self.agents.values()))

    def with_agents(self, agents: Mapping[str, AgentFunction]) -> FunctionTable:
        """加上智能体工具；和操作重名的不要（校验会拦住，这里只是兜底）。"""
        kept = {name: item for name, item in agents.items() if name not in self.targets}
        return replace(self, agents=MappingProxyType(kept))


NO_FUNCTIONS = FunctionTable(MappingProxyType({}))


async def load_functions(ctx: NodeContext, binding_ids: Sequence[str]) -> FunctionTable:
    """配置里的绑定快照里都得有，没有的按 TOOL_UNAVAILABLE 失败（第 26 节）。

    没绑工具时不调 toolhub。函数名重了只留第一个（toolhub 保证同一个智能体内不重）。
    """
    recorded = ctx.meta.bindings
    wanted = list(dict.fromkeys(binding_ids))
    missing = [binding_id for binding_id in wanted if binding_id not in recorded]
    if missing:
        message = f"发布的版本里没有工具绑定 {'、'.join(missing)}"
        raise NodeExecutionError(RunErrorCode.TOOL_UNAVAILABLE, message)
    if not wanted:
        return NO_FUNCTIONS
    described = await ctx.toolhub.describe_bindings(ctx.meta.agent_id, wanted)
    targets: dict[str, ToolTarget] = {}
    for binding_id in wanted:
        current = {item.operation: item for item in described.get(binding_id, ())}
        for operation in recorded[binding_id].operations:
            descriptor = current.get(operation.operation)
            if descriptor is not None and operation.function_name not in targets:
                targets[operation.function_name] = target_of(operation, descriptor)
    return FunctionTable(MappingProxyType(targets))


def unknown_function_result(call: ToolCallPart) -> CanonicalMessage:
    """模型调了没提供的函数：交回「调用失败」，由它换个办法（M2.1 起的做法）。"""
    message = f"调用失败：没有名为 {call.name} 的函数"
    return tool_result_message(call.id, call.name, message, is_error=True)


def result_message(tool_call_id: str, name: str, outcome: CallOutcome) -> CanonicalMessage:
    failed = outcome.status != "succeeded"
    return tool_result_message(tool_call_id, name, outcome.content, is_error=failed)


@dataclass(frozen=True, slots=True)
class DeferredCall:
    """要确认的调用：这一轮其余的调用跑完以后再记待处理项。announced：tool.call 已经发过。"""

    part: ToolCallPart
    call: Invocation
    target: ToolTarget
    announced: bool = False


@dataclass(frozen=True, slots=True)
class TurnResult:
    """slots 按模型给的顺序；pending 不为空时整轮暂停，顺序同 slots 里的 PendingCall。"""

    slots: tuple[TurnSlot, ...]
    pending: tuple[ToolConfirmationItem, ...]


class ToolTurn:
    """一轮回复里的工具调用。

    records 是 detail.tool_calls：按决定调用的先后追加，等确认的那几项处理后原地改成最终结果。
    log 是这个节点调模型的记录：智能体工具的子运行用量并进它的合计。
    """

    def __init__(
        self,
        ctx: NodeContext,
        node_id: str,
        table: FunctionTable,
        records: list[dict[str, Any]],
        *,
        log: CallLog,
    ) -> None:
        self._ctx = ctx
        self._node_id = node_id
        self._table = table
        self._records = records
        self._log = log
        self._used = {str(item["call_id"]) for item in records}

    async def run(self, calls: Sequence[ToolCallPart]) -> TurnResult:
        handled: list[CanonicalMessage | DeferredCall] = []
        # 顺序执行：按模型给的顺序逐个调用，后一个可能依赖前一个的副作用
        for part in calls:
            handled.append(await self._handle(part))
        slots: list[TurnSlot] = []
        pending: list[ToolConfirmationItem] = []
        for item in handled:
            if isinstance(item, DeferredCall):
                confirmation, waiting = await self._defer(item)
                pending.append(confirmation)
                slots.append(waiting)
            else:
                slots.append(item)
        return TurnResult(tuple(slots), tuple(pending))

    async def settle(
        self, slots: Sequence[TurnSlot], resolutions: Sequence[Resolution]
    ) -> list[CanonicalMessage]:
        """恢复：按暂停时的顺序处理等确认的调用，返回这一轮全部交回模型的结果。"""
        waiting = [slot for slot in slots if isinstance(slot, PendingCall)]
        matched = iter(match_resolutions([slot.item_id for slot in waiting], resolutions))
        messages: list[CanonicalMessage] = []
        # 顺序执行：批准了的按模型给的顺序逐个调用
        for slot in slots:
            if isinstance(slot, PendingCall):
                messages.append(await self._resolve(slot, next(matched)))
            else:
                messages.append(slot)
        return messages

    async def _handle(self, part: ToolCallPart) -> CanonicalMessage | DeferredCall:
        function = self._table.agents.get(part.name)
        if function is not None:
            return await self._call_agent(part, function)
        target = self._table.targets.get(part.name)
        if target is None:
            return unknown_function_result(part)
        call = self._invocation(part, target)
        problem = argument_problem(target, call)
        if problem is not None:
            return await self._refuse(part, call, problem)
        return await self._call_operation(DeferredCall(part, call, target))

    async def _refuse(self, part: ToolCallPart, call: Invocation, problem: str) -> CanonicalMessage:
        """参数不合法：不发出调用，说明交回模型。"""
        await announce(self._ctx, self._node_id, call)
        outcome = await invalid_arguments(self._ctx, self._node_id, call, message=problem)
        self._records.append(self._record(call, outcome))
        return result_message(part.id, part.name, outcome)

    async def _call_operation(self, planned: DeferredCall) -> CanonicalMessage | DeferredCall:
        """参数合法的操作：要确认的留到这一轮最后，其余的现在就调。"""
        part, call = planned.part, planned.call
        if planned.target.confirm:
            return planned
        await announce(self._ctx, self._node_id, call)
        try:
            outcome = await self._invoke(call)
        except ConfirmationRequiredError:
            found = await replan(self._ctx, self._node_id, call, self._find_target(call))
            if isinstance(found, ToolTarget):
                return DeferredCall(part, call, found, announced=True)
            outcome = found
        self._records.append(self._record(call, outcome))
        self._stop_if_fatal(outcome)
        return result_message(part.id, part.name, outcome)

    async def _find_target(self, call: Invocation) -> ToolTarget:
        """按现在的描述重新找这次调用的操作。"""
        return await find_target(self._ctx, call.binding_id, call.operation)

    async def _invoke(self, call: Invocation, *, confirmed: bool = False) -> CallOutcome:
        return await invoke(self._ctx, self._node_id, call, confirmed=confirmed)

    def _record(self, call: Invocation, outcome: CallOutcome | None = None) -> dict[str, Any]:
        return record(call, outcome)

    async def _call_agent(self, part: ToolCallPart, function: AgentFunction) -> CanonicalMessage:
        """智能体工具：先把这次调用记进详情，再记子运行的用量（可能超了上限，让节点失败）。"""
        given = parse_arguments(part.arguments_json)
        call = AgentToolCall(self._node_id, self._unique(part.id), function, given)
        outcome = await call_agent_tool(self._ctx, call)
        self._records.append(outcome.record)
        if outcome.usage != StepUsage():
            self._log.absorb(outcome.usage)
            self._ctx.charge_tokens(outcome.usage)
        return tool_result_message(part.id, part.name, outcome.content, is_error=outcome.failed)

    async def _defer(self, deferred: DeferredCall) -> tuple[ToolConfirmationItem, PendingCall]:
        call = deferred.call
        if not deferred.announced:
            await announce(self._ctx, self._node_id, call)
        item = self._ctx.pending_confirmation(pending_tool(deferred.target, call))
        self._records.append(self._record(call))
        waiting = PendingCall(item.item_id, deferred.part.id, call, len(self._records) - 1)
        return item, waiting

    async def _resolve(self, slot: PendingCall, resolution: Resolution) -> CanonicalMessage:
        call = slot.call
        if is_approved(resolution):
            outcome = await self._invoke(call, confirmed=True)
        else:
            outcome = await reject(self._ctx, self._node_id, call, resolution)
        self._records[slot.record] = self._record(call, outcome)
        self._stop_if_fatal(outcome)
        return result_message(slot.tool_call_id, call.function_name or call.operation, outcome)

    def _invocation(self, part: ToolCallPart, target: ToolTarget) -> Invocation:
        given = parse_arguments(part.arguments_json)
        return Invocation(
            call_id=self._unique(part.id),
            binding_id=target.binding_id,
            operation=target.operation,
            arguments=given.values,
            function_name=part.name,
            raw_arguments=None if given.problem is None else given.raw,
            problem=given.problem,
        )

    def _unique(self, raw: str) -> str:
        base = raw or FALLBACK_CALL_ID
        candidate, suffix = base, 2
        while candidate in self._used:
            candidate = f"{base}{CALL_ID_SUFFIX}{suffix}"
            suffix += 1
        self._used.add(candidate)
        return candidate

    @staticmethod
    def _stop_if_fatal(outcome: CallOutcome) -> None:
        if outcome.fatal_for_agent and outcome.error is not None:
            raise NodeExecutionError(outcome.error.code, outcome.error.message)
