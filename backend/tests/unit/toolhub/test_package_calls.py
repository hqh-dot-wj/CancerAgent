"""从仓库装的函数包经 call_operation 的调用（docs/design/store-v1.md 第 9 节、7.6、8.4）。

走 ToolhubServiceImpl 和真的 ObjectArchives，对象存储是内存版，executor 换成 FakeExecutor。和后台
编写的函数工具共用的步骤（超长的输出、解密失败、取消等）在 test_toolhub_function_calls.py 里测，这里
测包特有的：代码、入口、权限从哪取，读不出制品时怎么结束，以及共用的步骤在包上也生效。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from app.core.config import Settings
from app.core.telemetry import TelemetryManager
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_FUNCTION,
    ExecuteRequest,
)
from app.iam.permissions import Level
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.limits import BREAKER_FAILURES
from app.toolhub.executor.client import REQUEST_MAX_BYTES
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.executor.redact import MARKER
from app.toolhub.service import ToolCallResult
from app.toolhub.tables import ToolBindingTable
from tests.helpers.agentpkg import (
    SamplePackage,
    config_schema,
    flip_byte,
    function_package,
    operation,
    skill_package,
)
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.toolhub_execution_fakes import AGENT_A, PUBLISHER
from tests.helpers.toolhub_function_fakes import (
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    FunctionHarness,
    Reply,
    failed_reply,
    ok_reply,
)
from tests.helpers.toolhub_package_fakes import PackageWorld, build_package_harness

pytestmark = pytest.mark.unit

ARGUMENTS = {"text": "你好"}
UNREADABLE = "读不到已安装的包，请管理员重新安装"
NOT_RUN = "执行服务暂时不可用，函数没有运行"
WAIT_SECONDS = 5


def _package(version: str = "1.0.0", **fields: Any) -> SamplePackage:
    """要密钥、要联网的函数包，两个操作：count_words 没有副作用，publish 有。"""
    values: dict[str, Any] = {
        "operations": [operation(), operation("publish", side_effect=True)],
        "config": config_schema(),
        "permissions": {
            "network": ["api.example.com", "*.example.org"],
            "limits": {"timeoutSeconds": 60, "memoryMb": 512},
        },
    }
    return function_package(version, **(values | fields))


@dataclass
class Installed:
    """装好、绑定好的包和它的服务。"""

    package: SamplePackage
    world: PackageWorld
    built: FunctionHarness
    binding: ToolBindingTable

    async def call(
        self,
        name: str = "count_words",
        arguments: dict[str, Any] | None = None,
        *,
        seconds: float = 120.0,
    ) -> ToolCallResult:
        """publish 有副作用，按用户批准过的调。"""
        return await self.built.harness.service.call_operation(
            self.binding.id,
            name,
            ARGUMENTS if arguments is None else arguments,
            self.built.harness.ctx(seconds=seconds, confirmed=name == "publish"),
        )

    @property
    def requests(self) -> list[ExecuteRequest]:
        return self.built.executor.requests

    @property
    def notes(self) -> list[str]:
        """写进 last_call_error 的说明。"""
        return [message for _, message, _ in self.world.call_errors]


def _installed(
    settings: Settings,
    *replies: Reply,
    package: SamplePackage | None = None,
    world: PackageWorld | None = None,
    telemetry: TelemetryManager | None = None,
    **columns: Any,
) -> Installed:
    package = package or _package()
    world = world or PackageWorld()
    values = {"config": {"limit": 5}, "secrets": {"api_key": SECRET_VALUE}} | columns
    tool = world.install(package, **values)
    built = build_package_harness(settings, world, *replies, telemetry=telemetry)
    built.harness.grants.levels[tool.id] = Level.USE
    return Installed(package, world, built, world.bind(tool))


# ---------------------------------------------------------------- 请求


async def test_the_archive_and_the_entry_are_sent(test_settings: Settings) -> None:
    installed = _installed(test_settings, ok_reply({"count": 2}))

    result = await installed.call("publish")

    assert (result.status, result.data) == ("succeeded", {"count": 2})
    (request,) = installed.requests
    assert request.kind == EXECUTION_KIND_FUNCTION
    assert request.source == ""
    assert request.package == installed.package.data
    assert request.package_sha256 == installed.package.sha256
    assert request.entry == "text_tools.publish:publish"
    assert request.runtime == "python-3.13"
    assert list(request.allowed_domains) == ["*.example.org", "api.example.com"]
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (60_000, 512)
    assert json.loads(request.arguments_json) == ARGUMENTS
    # region 没填，用 schema 的 default；密钥项不进 config
    assert json.loads(request.config_json) == {"region": "cn", "limit": 5}
    assert dict(request.secrets) == {"API_KEY": SECRET_VALUE}


async def test_omitted_permissions_mean_no_network_and_default_limits(
    test_settings: Settings,
) -> None:
    package = function_package()
    installed = _installed(test_settings, package=package, config={}, secrets={}, timeout_ms=90_000)

    await installed.call()

    (request,) = installed.requests
    assert list(request.allowed_domains) == []
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (30_000, 256)
    assert (request.config_json, dict(request.secrets)) == (b"{}", {})


@pytest.mark.parametrize(
    ("declared", "tool_ms", "left", "expected"),
    [(10, 300_000, 120.0, 10_000), (60, 20_000, 120.0, 20_000), (60, 60_000, 5.0, 5_000)],
    ids=["manifest", "tool", "run"],
)
async def test_the_timeout_is_the_smallest_of_the_three(
    test_settings: Settings, declared: int, tool_ms: int, left: float, expected: int
) -> None:
    package = _package(permissions={"limits": {"timeoutSeconds": declared}})
    installed = _installed(test_settings, package=package, timeout_ms=tool_ms)

    await installed.call(seconds=left)

    assert installed.requests[0].limits.timeout_ms == expected


async def test_per_binding_values_come_from_the_binding(test_settings: Settings) -> None:
    world = PackageWorld()
    tool = world.install(_package(), mode=CredentialMode.PER_BINDING)
    binding = world.bind(tool, config={"limit": 7}, secrets={"api_key": OTHER_SECRET_VALUE})
    built = build_package_harness(test_settings, world)

    result = await built.harness.service.call_operation(
        binding.id, "count_words", ARGUMENTS, built.harness.ctx()
    )

    assert result.status == "succeeded"
    (request,) = built.executor.requests
    assert json.loads(request.config_json) == {"region": "cn", "limit": 7}
    assert dict(request.secrets) == {"API_KEY": OTHER_SECRET_VALUE}


async def test_the_version_number_on_the_tool_picks_the_code(test_settings: Settings) -> None:
    """升级、回滚只换工具上的版本号，下一次调用就用新的那一版。"""
    installed = _installed(test_settings)
    newer = _package("1.1.0", operations=[operation(entry="text_tools.v2:count")])
    (tool,) = installed.world.tools.values()
    installed.world.add_package_version(tool, newer)

    await installed.call()
    tool.package_version = newer.version
    await installed.call()

    sent = [(request.package_sha256, request.entry) for request in installed.requests]
    assert sent == [
        (installed.package.sha256, "text_tools.count_words:count_words"),
        (newer.sha256, "text_tools.v2:count"),
    ]


# ---------------------------------------------------------------- 没调到 executor


async def test_missing_required_config_makes_the_package_uncallable(
    test_settings: Settings,
) -> None:
    installed = _installed(test_settings, secrets={})
    service, binding_id = installed.built.harness.service, installed.binding.id

    result = await installed.call()
    described = await service.describe_bindings(str(AGENT_A), [binding_id])
    issues = await service.check_bindings(str(AGENT_A), [(binding_id, "count_words")], PUBLISHER)

    assert (result.status, result.error_code) == ("failed", "TOOL_UNAVAILABLE")
    assert result.error_message == "工具必填的配置还没有填"
    assert installed.requests == []
    assert described[binding_id] == ()
    assert [issue.code for issue in issues] == ["PACKAGE_CONFIG_MISSING"]


@pytest.mark.parametrize("broken", ["changed", "missing", "version", "operation"])
async def test_a_package_that_cannot_be_read_is_unavailable(
    test_settings: Settings, broken: str
) -> None:
    installed = _installed(test_settings)
    (row,) = installed.world.package_versions.values()
    if broken == "changed":
        installed.world.storage.upload(row.object_key, flip_byte(installed.package.data))
    elif broken == "missing":
        installed.world.storage.objects.clear()
    elif broken == "version":
        installed.world.package_versions.clear()
    else:
        row.manifest = row.manifest | {"operations": [operation("publish")]}

    result = await installed.call()

    assert (result.status, result.error_code) == ("failed", "TOOL_UNAVAILABLE")
    assert result.error_message == UNREADABLE
    assert installed.requests == []
    assert installed.notes == [UNREADABLE]


@dataclass
class StuckStorage(FakeObjectStorage):
    """读不出来，也不报错，直到 released。"""

    released: asyncio.Event = field(default_factory=asyncio.Event)

    async def get_bytes(self, key: str) -> bytes:
        await self.released.wait()
        return await super().get_bytes(key)


async def test_reading_the_archive_stops_when_the_run_is_out_of_time(
    test_settings: Settings,
) -> None:
    storage = StuckStorage()
    installed = _installed(test_settings, world=PackageWorld(storage=storage))

    async with asyncio.timeout(WAIT_SECONDS):
        late = await installed.call(seconds=0.05)
    storage.released.set()
    async with asyncio.timeout(WAIT_SECONDS):
        retried = await installed.call()

    assert (late.status, late.error_code) == ("timeout", "TOOL_TIMEOUT")
    assert installed.notes == []
    assert retried.status == "succeeded"
    assert len(installed.requests) == 1


async def test_only_the_values_count_toward_the_one_mib_limit(test_settings: Settings) -> None:
    noise = hashlib.shake_256(b"words").digest(2 * REQUEST_MAX_BYTES)  # 压不小的内容
    installed = _installed(test_settings, package=_package(files={"src/words.bin": noise}))

    refused = await installed.call(arguments={"text": "x" * REQUEST_MAX_BYTES})
    sent = await installed.call()

    assert (refused.status, refused.error_code) == ("failed", "TOOL_FAILED")
    assert refused.error_message == "参数和配置合计超过 1 MiB"
    assert sent.status == "succeeded"
    (request,) = installed.requests
    assert len(request.package) > REQUEST_MAX_BYTES


async def test_a_script_is_not_called_like_a_function(test_settings: Settings) -> None:
    """技能的脚本要在工作区里跑，这里没有配 Redis，所以不跑。完整的流程要库，在集成测试
    test_toolhub_skill_calls_pg.py 里。"""
    installed = _installed(test_settings, package=skill_package(), config={}, secrets={})

    script = await installed.call("check_video", {"args": ["a.mp4"]})
    unknown = await installed.call("no_such_script", {})

    assert (script.status, script.error_code) == ("failed", "TOOL_FAILED")
    assert script.error_message == "没有配置 Redis，技能的工作区用不了"
    assert (unknown.error_code, unknown.error_message) == (
        "TOOL_ARGUMENTS_INVALID",
        "技能里没有这个脚本",
    )
    assert installed.requests == []
    assert installed.notes == [script.error_message]


# ---------------------------------------------------------------- 结果


async def test_an_output_against_the_schema_is_a_failure(test_settings: Settings) -> None:
    schema = {
        "type": "object",
        "properties": {"count": {"type": "integer"}},
        "required": ["count"],
    }
    package = _package(operations=[operation(outputSchema=schema)])
    installed = _installed(test_settings, ok_reply({"count": "两个"}), package=package)

    result = await installed.call()

    assert (result.status, result.error_code) == ("failed", "TOOL_FAILED")
    assert (result.error_message or "").startswith("函数的返回值不符合输出 schema：/count：")
    assert result.data is None


async def test_secrets_are_redacted_from_results(test_settings: Settings) -> None:
    replies = [
        ok_reply({"echo": SECRET_VALUE}),
        failed_reply("CODE_ERROR", f"bad key {SECRET_VALUE}", error_type="ValueError"),
    ]
    installed = _installed(test_settings, *replies)

    echoed = await installed.call()
    failed = await installed.call()

    assert (echoed.data, echoed.text) == ({"echo": MARKER}, f'{{"echo":"{MARKER}"}}')
    assert failed.error_message == f"函数出错：ValueError：bad key {MARKER}"
    assert installed.notes == [failed.error_message]


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (failed_reply("PACKAGE_INVALID", "包的 sha256 不符"), "PACKAGE_INVALID"),
        (failed_reply("RUNTIME_UNAVAILABLE", "没有 python-3.13"), "RUNTIME_UNAVAILABLE"),
        (failed_reply("SANDBOX_BUSY"), "SANDBOX_BUSY"),
        (ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务"), "SANDBOX_ERROR"),
    ],
)
async def test_executor_side_failures_carry_the_code_only_in_the_note(
    test_settings: Settings, reply: Reply, code: str
) -> None:
    installed = _installed(test_settings, reply)

    result = await installed.call()

    assert (result.status, result.error_code) == ("failed", "TOOL_FAILED")
    assert result.error_message == NOT_RUN
    assert installed.notes == [f"{NOT_RUN}（{code}）"]


async def test_a_timeout_in_the_sandbox_is_a_timeout(test_settings: Settings) -> None:
    result = await _installed(test_settings, failed_reply("TIMEOUT")).call()

    assert (result.status, result.error_code) == ("timeout", "TOOL_TIMEOUT")


@pytest.mark.parametrize("code", ["PACKAGE_INVALID", "RUNTIME_UNAVAILABLE"])
async def test_package_problems_do_not_open_the_breaker(test_settings: Settings, code: str) -> None:
    installed = _installed(test_settings, failed_reply(code))

    for _ in range(BREAKER_FAILURES + 1):
        await installed.call()

    assert len(installed.requests) == BREAKER_FAILURES + 1


async def test_calls_are_audited_and_counted_as_functions(test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    installed = _installed(test_settings, telemetry=telemetry)
    (tool,) = installed.world.tools.values()

    await installed.call("count_words")
    await installed.call("publish", {"text": "机密值"})

    (row,) = installed.built.harness.audit.detached_rows
    assert (row.action, row.resource_id) == ("toolhub.operation.call", tool.id)
    assert (row.summary["operation"], row.summary["argument_keys"]) == ("publish", ["text"])
    assert "机密值" not in str(row.summary)
    labels = {"tool_type": "function", "status": "succeeded"}
    assert telemetry.registry.get_sample_value("ap_tool_executions_total", labels) == 2
