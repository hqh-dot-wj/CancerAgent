"""要确认的操作没带确认就不执行（docs/design/toolhub-v1.md 8.4，agent-v1.md 第 7 节）。

runtime 按节点开始时取的描述决定要不要请用户确认，这中间定义可能变了，所以 call_operation 自己把关。
MCP、后台编写的函数工具、从仓库装的函数包、技能的脚本走同一个判断，和描述里给 runtime 的也是同一个。
没执行的不算工具失败：不写 last_call_error，不动熔断，不扣限流，不记审计，只记指标。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from app.core.config import Settings
from app.core.telemetry import TelemetryManager
from app.toolhub.execution.limits import BREAKER_FAILURES
from app.toolhub.service import CONFIRMATION_REQUIRED, ToolCallResult
from app.toolhub.tables import ToolBindingTable, ToolOperationTable
from tests.helpers.agentpkg import function_package, skill_package
from tests.helpers.toolhub_execution_fakes import AGENT_A, Harness, build_harness, failed
from tests.helpers.toolhub_function_fakes import OPERATION, FunctionWorld, build_function_harness
from tests.helpers.toolhub_package_fakes import PackageWorld, build_package_harness

pytestmark = pytest.mark.unit

SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
}
KINDS = ["mcp", "function", "package", "skill"]


@dataclass
class Subject:
    """一个绑定好的操作。definition 是库里的那一行：改它就是管理员改了定义，或者工具升级了。"""

    harness: Harness
    binding: ToolBindingTable
    definition: ToolOperationTable
    arguments: dict[str, Any]
    sent: Callable[[], int]  # 真正发出去几次

    async def call(
        self, arguments: dict[str, Any] | None = None, *, confirmed: bool = False, **ctx: Any
    ) -> ToolCallResult:
        return await self.harness.service.call_operation(
            self.binding.id,
            self.definition.name,
            self.arguments if arguments is None else arguments,
            self.harness.ctx(confirmed=confirmed, **ctx),
        )

    @property
    def traces(self) -> tuple[list[Any], list[str]]:
        """last_call_error 和审计。"""
        return self.harness.world.call_errors, self.harness.audit.actions()


def _mcp(settings: Settings, **options: Any) -> Subject:
    harness = build_harness(settings, **options)
    tool = harness.world.add_tool()
    definition = harness.world.add_operation(tool, "create", input_schema=SCHEMA)
    binding = harness.world.add_binding(tool, operations=["create"])
    calls = harness.caller.calls
    return Subject(harness, binding, definition, {"text": "你好"}, lambda: len(calls))


def _function(settings: Settings) -> Subject:
    built = build_function_harness(settings, FunctionWorld())
    tool, definition, _version = built.world.add_function_tool()
    assert definition.name == OPERATION
    binding = built.world.add_function_binding(tool)
    requests = built.executor.requests
    return Subject(built.harness, binding, definition, {"text": "你好"}, lambda: len(requests))


def _package(settings: Settings) -> Subject:
    world = PackageWorld()
    tool = world.install(function_package())
    built = build_package_harness(settings, world)
    requests = built.executor.requests
    (definition,) = world.operations
    return Subject(
        built.harness, world.bind(tool), definition, {"text": "你好"}, lambda: len(requests)
    )


def _skill(settings: Settings) -> Subject:
    world = PackageWorld()
    tool = world.install(skill_package())
    built = build_package_harness(settings, world)
    requests = built.executor.requests
    definition = next(row for row in world.operations if row.name == "check_video")
    return Subject(
        built.harness, world.bind(tool), definition, {"args": ["a.mp4"]}, lambda: len(requests)
    )


def _subject(kind: str, settings: Settings) -> Subject:
    makers = {"mcp": _mcp, "function": _function, "package": _package, "skill": _skill}
    return makers[kind](settings)


# ---------------------------------------------------------------- 把关


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("source", ["definition", "binding"])
async def test_an_unconfirmed_call_is_not_made(
    test_settings: Settings, kind: str, source: str
) -> None:
    """取描述时不用确认，之后定义标了副作用、或者绑定设了需确认：下一次调用就要确认。"""
    subject = _subject(kind, test_settings)
    if source == "definition":
        subject.definition.side_effect = True
    else:
        subject.binding.require_confirmation = True

    refused = await subject.call()

    assert (refused.status, refused.error_code) == ("failed", CONFIRMATION_REQUIRED)
    assert "没有执行" in (refused.error_message or "")
    assert subject.sent() == 0
    assert subject.traces == ([], [])


@pytest.mark.parametrize("kind", ["mcp", "function", "package"])
async def test_a_confirmed_call_is_made(test_settings: Settings, kind: str) -> None:
    subject = _subject(kind, test_settings)
    subject.definition.side_effect = True

    result = await subject.call(confirmed=True)

    assert result.status == "succeeded"
    assert subject.sent() == 1
    # 真的调了，有副作用的记审计
    assert subject.traces == ([], ["toolhub.operation.call"])


@pytest.mark.parametrize("kind", KINDS)
async def test_calls_that_need_no_confirmation_are_unaffected(
    test_settings: Settings, kind: str
) -> None:
    result = await _subject(kind, test_settings).call()
    assert result.error_code != CONFIRMATION_REQUIRED


@pytest.mark.parametrize("side_effect", [True, False])
@pytest.mark.parametrize("required", [True, False])
async def test_the_description_and_the_check_agree(
    test_settings: Settings, side_effect: bool, required: bool
) -> None:
    subject = _mcp(test_settings)
    subject.definition.side_effect = side_effect
    subject.binding.require_confirmation = required

    described = await subject.harness.service.describe_bindings(str(AGENT_A), [subject.binding.id])
    result = await subject.call()

    ((item,),) = described.values()
    assert item.requires_confirmation is (side_effect or required)
    assert (result.error_code == CONFIRMATION_REQUIRED) is item.requires_confirmation


# ---------------------------------------------------------------- 顺序：参数在前，熔断、限流在后


@pytest.mark.parametrize("kind", ["mcp", "function", "package"])
async def test_invalid_arguments_come_first(test_settings: Settings, kind: str) -> None:
    subject = _subject(kind, test_settings)
    subject.definition.side_effect = True

    result = await subject.call({"text": 1})

    assert result.error_code == "TOOL_ARGUMENTS_INVALID"
    assert subject.sent() == 0


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"args": "a.mp4"}, "args"),
        ({"args": ["a\x00b"]}, "args 的第 1 项有 NUL 字符"),
        ({"files": {"../a.md": "x"}}, "files 里的路径 '../a.md'"),
    ],
)
async def test_scripts_that_cannot_run_are_not_worth_asking(
    test_settings: Settings, arguments: dict[str, Any], problem: str
) -> None:
    """输入结构里写不了的几条（script_problem）也先查。"""
    subject = _skill(test_settings)
    subject.definition.side_effect = True

    result = await subject.call(arguments)

    assert result.error_code == "TOOL_ARGUMENTS_INVALID"
    assert problem in (result.error_message or "")


async def test_refusals_do_not_use_up_the_rate_limit(test_settings: Settings) -> None:
    subject = _mcp(test_settings)
    subject.harness.world.tools[subject.binding.tool_id].rate_limit_per_minute = 1
    subject.definition.side_effect = True

    for _ in range(3):
        assert (await subject.call()).error_code == CONFIRMATION_REQUIRED

    assert (await subject.call(confirmed=True)).status == "succeeded"


async def test_refusals_leave_the_breaker_alone(test_settings: Settings) -> None:
    """不算失败，也不算成功：连续失败的计数照旧往上走；熔断以后没确认的照样先要确认。"""
    subject = _mcp(test_settings)
    subject.definition.side_effect = True
    subject.harness.caller.outcomes.extend(failed("connection") for _ in range(BREAKER_FAILURES))

    for _ in range(BREAKER_FAILURES):
        await subject.call()
        await subject.call(confirmed=True)
    refused, blocked = await subject.call(), await subject.call(confirmed=True)

    assert subject.sent() == BREAKER_FAILURES
    assert refused.error_code == CONFIRMATION_REQUIRED
    assert "暂停" in (blocked.error_message or "")


async def test_refusals_are_counted(test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    subject = _mcp(test_settings, telemetry=telemetry)
    subject.definition.side_effect = True

    await subject.call()

    labels = {"tool_id": subject.binding.tool_id, "error_code": CONFIRMATION_REQUIRED}
    assert telemetry.registry.get_sample_value("ap_toolhub_call_errors_total", labels) == 1
