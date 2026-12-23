"""技能的激活、读文件和脚本（docs/design/store-v1.md 10.1、10.2，真实 PostgreSQL）。

技能包的行用平台装包的同一套代码写进库，制品放内存版的对象存储；executor 换成会改工作区的替身，锁
用内存版的 Redis。

- 从激活到清理的完整一遍：后一次脚本接着前一次的工作区；
- 停用、吊销、缺配置、绑定不在、参数不对、没有配 Redis 或对象存储，各给什么错误码；
- 工作区不丢也不乱：同一个会话的两次执行排队，被别人抢先写了的不算数，执行失败、快照不合规时还是上
  一份；
- 密钥：脚本打印的、写进文件的，交给模型之前都换掉，包括同一个智能体的另一个技能的。
"""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import update

from app.core.config import Settings
from app.core.storage import StoredObjectInfo, skill_workspace_key
from app.core.telemetry import TelemetryManager
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_SCRIPT,
    ExecuteRequest,
)
from app.core.utils import utcnow
from app.toolhub.enums import CredentialMode, ToolStatus
from app.toolhub.execution.limits import BREAKER_FAILURES
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.executor.redact import MARKER
from app.toolhub.service import ToolCallResult
from app.toolhub.skill_tables import SkillWorkspaceTable
from app.toolhub.skills.errors import WorkspaceUnavailableError
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.purging import purge_expired_sessions
from app.toolhub.skills.sessions import (
    RELEASED_RETENTION,
    SkillSessions,
    lock_name,
    session_retention,
)
from app.toolhub.skills.snapshot import Workspace, pack
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.agentpkg import SamplePackage, config_schema, flip_byte, skill_package
from tests.helpers.knowledge_fakes import FakeObjectStorage
from tests.helpers.toolhub_execution_fakes import AGENT_B
from tests.helpers.toolhub_function_fakes import (
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    failed_reply,
    set_secrets,
    stream,
)
from tests.helpers.toolhub_skill_fakes import (
    RUN,
    SESSION,
    Factory,
    LateStorage,
    SkillRig,
    StallingStorage,
    seed_skill,
    skill_rig,
)

pytestmark = pytest.mark.integration

WAIT_SECONDS = 10
SKILL_FILES = ["SKILL.md", "references/api.md", "scripts/check_video.py", "scripts/publish.py"]


def _append(name: str) -> Callable[[ExecuteRequest, Workspace], Any]:
    """往 name 后面接一行参数。"""

    async def script(request: ExecuteRequest, workspace: Workspace) -> dict[str, Any]:
        line = " ".join(request.args).encode() + b"\n"
        workspace.write(name, workspace.files.get(name, b"") + line)
        return {"stdout": stream("好了\n")}

    return script


def _reporter() -> SamplePackage:
    """同一个智能体的另一个技能，也要密钥。"""
    return skill_package(
        package_id="com.example/reporter", displayName="周报生成", config=config_schema()
    )


def _failure(result: ToolCallResult) -> tuple[str, str | None]:
    return result.status, result.error_code


async def _tool(rig: SkillRig) -> InstalledToolTable:
    async with rig.factory() as session:
        tool = await session.get(InstalledToolTable, rig.skill.installed.tool.id)
    assert tool is not None
    return tool


# ---------------------------------------------------------------- 完整一遍


async def test_a_skill_from_activation_to_cleanup(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async def script(request: ExecuteRequest, workspace: Workspace) -> dict[str, Any]:
        source = workspace.files["data/in.csv"]
        workspace.write("outputs/report.txt", source * (len(workspace.files) + 1))
        return {"stdout": stream(f"读到 {len(source)} 字节\n")}

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        activated = await rig.activate()
        reference = await rig.read("references/api.md")
        first = await rig.run(args=["--check"], files={"data/in.csv": "a,b\n"})
        second = await rig.run("publish")
        report = await rig.read("/workspace/outputs/report.txt")
        exported = await rig.service.export_skill_files(rig.ctx())
        await rig.service.release_skill_sessions(RUN)
        released = await rig.row()
        later = utcnow() + RELEASED_RETENTION + timedelta(minutes=1)
        purged = await purge_expired_sessions(
            pg_session_factory,
            SkillObjects(rig.storage),
            now=later,
        )

        assert activated.text == "# 用法\n\n先运行 check_video，再运行 publish。\n"
        assert activated.data == {"files": SKILL_FILES}
        assert (reference.status, reference.text) == ("succeeded", "# 接口说明\n")
        assert first.text == (
            "退出码：0\n标准输出：\n读到 4 字节\n工作区的变化：\n新增 outputs/report.txt（8 B）"
        )
        assert second.text.endswith("修改 outputs/report.txt（12 B）")
        assert report.text == "a,b\n" * 3
        (output,) = exported.files
        assert (exported.status, output.name, output.size) == ("succeeded", "report.txt", 12)
        assert rig.storage.objects[output.object_key].data == b"a,b\n" * 3
        assert released is not None and released.seq == 2
        assert (purged.purged, purged.left) == (1, 0)
        assert await rig.row() is None
        assert rig.keys() == [output.object_key]


async def test_the_executor_gets_the_script_and_its_limits(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    limits = {"timeoutSeconds": 20, "memoryMb": 512}
    package = skill_package(
        config=config_schema(), permissions={"network": ["api.example.com"], "limits": limits}
    )
    seed = {"package": package, "secrets": {"api_key": SECRET_VALUE}, "config": {"limit": 5}}
    async with skill_rig(pg_session_factory, test_settings, **seed) as rig:
        result = await rig.run("publish", args=["--title", "你好"])

    (request,) = rig.executor.requests
    assert result.status == "succeeded"
    assert request.kind == EXECUTION_KIND_SCRIPT
    assert (request.package, request.package_sha256) == (package.data, package.sha256)
    assert (request.script, list(request.args)) == ("scripts/publish.py", ["--title", "你好"])
    assert (request.runtime, request.workspace) == ("python-3.13", b"")
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (20_000, 512)
    assert list(request.allowed_domains) == ["api.example.com"]
    assert dict(request.secrets) == {"API_KEY": SECRET_VALUE}
    assert request.request_id == "idem-pg-skill-0001"


async def test_a_non_zero_exit_is_still_a_success(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """脚本自己报的错交给模型看，不算工具出错；写下的文件照样留着。"""

    async def script(_request: ExecuteRequest, workspace: Workspace) -> dict[str, Any]:
        workspace.write("log.txt", b"x")
        return {"exit_code": 1, "stderr": stream("ValueError: 缺少标题\n")}

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        result = await rig.run()
        saved = await rig.saved()
        tool = await _tool(rig)

    assert result.status == "succeeded"
    assert result.text.startswith("退出码：1\n标准错误：\nValueError: 缺少标题\n")
    assert saved.files == {"log.txt": b"x"}
    assert tool.last_call_error is None


async def test_a_script_with_side_effects_is_audited(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        await rig.run("check_video")
        await rig.run("publish", args=["--title", "正文"], files={"a.txt": "内容"})

    (event,) = rig.audit.detached_rows
    assert (event.action, event.resource_id) == (
        "toolhub.operation.call",
        rig.skill.installed.tool.id,
    )
    assert event.summary["operation"] == "publish"
    assert event.summary["argument_keys"] == ["args", "files"]


async def test_an_executor_that_is_down_is_counted_and_paused(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """熔断、指标、last_call_error 都照函数包的规则：连续连不上以后先停一会儿，不再发请求。"""

    async def down(_request: ExecuteRequest, _workspace: Workspace) -> ExecutorFailure:
        return ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务")

    telemetry = TelemetryManager(test_settings)
    async with skill_rig(pg_session_factory, test_settings, down, telemetry=telemetry) as rig:
        results = [await rig.run() for _ in range(BREAKER_FAILURES + 1)]
        tool = await _tool(rig)

    assert {_failure(result) for result in results} == {("failed", "TOOL_FAILED")}
    assert "连续失败后暂停调用" in (results[-1].error_message or "")
    assert len(rig.executor.requests) == BREAKER_FAILURES
    assert tool.last_call_error == "执行服务暂时不可用，脚本没有运行（SANDBOX_ERROR）"
    sample = telemetry.registry.get_sample_value
    calls = {"tool_type": "skill", "status": "failed"}
    assert sample("ap_tool_executions_total", calls) == BREAKER_FAILURES + 1
    errors = {"tool_id": tool.id, "error_code": "SANDBOX_ERROR"}
    assert sample("ap_toolhub_executor_errors_total", errors) == BREAKER_FAILURES


# ---------------------------------------------------------------- 不能用、不合规


async def _change_tool(rig: SkillRig, **columns: Any) -> None:
    async with rig.factory() as session:
        tool_id = rig.skill.installed.tool.id
        await session.execute(
            update(InstalledToolTable).where(InstalledToolTable.id == tool_id).values(**columns)
        )
        await session.commit()


@pytest.mark.parametrize(
    ("columns", "code"),
    [
        ({"status": ToolStatus.DISABLED.value}, "TOOL_UNAVAILABLE"),
        ({"status": ToolStatus.REVOKED.value}, "REPUBLISH_REQUIRED"),
        ({"required_config": ["api_key"]}, "TOOL_UNAVAILABLE"),
    ],
    ids=["停用", "吊销", "缺配置"],
)
async def test_a_skill_that_cannot_be_used(
    pg_session_factory: Factory, test_settings: Settings, columns: dict[str, Any], code: str
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        await _change_tool(rig, **columns)

        results = [await rig.activate(), await rig.read("SKILL.md"), await rig.run()]

    assert [_failure(result) for result in results] == [("failed", code)] * 3
    assert all(result.error_message for result in results)
    assert rig.executor.requests == []


async def test_a_binding_that_is_gone_or_belongs_to_another_agent(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        other = rig.ctx(agent_id=AGENT_B)
        results = [
            await rig.service.activate_skill("bind_none", rig.ctx()),
            await rig.service.activate_skill(rig.binding_id, other),
            await rig.read("SKILL.md", ctx=other),
            await rig.run(ctx=other),
        ]

    assert {_failure(result) for result in results} == {("failed", "REPUBLISH_REQUIRED")}
    assert rig.executor.requests == []


async def test_a_wrong_name_or_path_goes_back_to_the_model(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        await rig.run(files={"data": "这是文件"})
        results = [
            await rig.run("no_such_script"),
            await rig.run(args=["a\x00b"]),
            await rig.run(files={"../a.txt": "x"}),
            await rig.run(files={"data/a.txt": "x"}),
            await rig.read("references/none.md"),
            await rig.read("../secret"),
            await rig.read("/workspace/none.txt"),
        ]

    assert {_failure(result) for result in results} == {("failed", "TOOL_ARGUMENTS_INVALID")}
    assert [result.error_message for result in results] == [
        "技能里没有这个脚本",
        "args 的第 1 项有 NUL 字符",
        "files 里的路径 '../a.txt' 有空段、. 或 ..",
        "'data/a.txt' 的上级目录在工作区里是文件",
        "技能目录里没有文件 'references/none.md'",
        "'../secret' 在技能目录之外；工作区里的文件要写成 /workspace/ 开头",
        "工作区里没有文件 '/workspace/none.txt'",
    ]
    assert len(rig.executor.requests) == 1


async def test_files_that_do_not_fit_are_the_callers_to_fix(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async def fill(_request: ExecuteRequest, workspace: Workspace) -> None:
        for index in range(1000):
            workspace.write(f"{index}.txt", b"")

    async with skill_rig(pg_session_factory, test_settings, fill) as rig:
        await rig.run()
        result = await rig.run(files={"more.txt": "x"})

    assert _failure(result) == ("failed", "TOOL_ARGUMENTS_INVALID")
    assert result.error_message == "写进 files 以后工作区超出上限：文件超过 1000 个"
    assert len(rig.executor.requests) == 1


async def test_a_changed_archive_cannot_be_used(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        key = rig.skill.installed.version.object_key
        rig.storage.upload(key, flip_byte(rig.skill.package.data))

        results = [await rig.read("references/api.md"), await rig.run()]
        activated = await rig.activate()

    assert [_failure(result) for result in results] == [("failed", "TOOL_UNAVAILABLE")] * 2
    assert activated.status == "succeeded"  # 说明存在库里，不读制品
    assert rig.executor.requests == []


@pytest.mark.parametrize(
    ("missing", "reason"),
    [("with_locks", "没有配置 Redis"), ("with_storage", "没有配置对象存储")],
)
async def test_without_redis_or_storage_scripts_do_not_run(
    pg_session_factory: Factory, test_settings: Settings, missing: str, reason: str
) -> None:
    async with skill_rig(pg_session_factory, test_settings, **{missing: False}) as rig:
        script = await rig.run()
        exported = await rig.service.export_skill_files(rig.ctx())
        activated = await rig.activate()
        reference = await rig.read("references/api.md")
        tool = await _tool(rig)

    assert _failure(script) == ("failed", "TOOL_FAILED")
    assert (script.error_message or "").startswith(reason)
    assert (exported.status, exported.error_code) == ("failed", "TOOL_FAILED")
    assert (exported.error_message or "").startswith(reason)
    assert activated.status == "succeeded"
    if missing == "with_locks":  # 制品也在对象存储里
        assert reference.status == "succeeded"
    assert rig.executor.requests == []
    assert tool.last_call_error == script.error_message


# ---------------------------------------------------------------- 工作区


async def test_files_are_there_for_the_script_and_kept(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """脚本什么都没改时，files 写进去的也留下；tmp 下的只给这一次用。"""
    seen: list[dict[str, bytes]] = []

    async def script(_request: ExecuteRequest, workspace: Workspace) -> None:
        seen.append(dict(workspace.files))

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run(files={"tmp/only.txt": "x"})
        nothing = await rig.row()
        result = await rig.run(files={"a.txt": "你好", "tmp/b.txt": "x"})
        await rig.run(files={"a.txt": "换掉"})
        saved = await rig.saved()

    assert nothing is None
    assert seen == [
        {"tmp/only.txt": b"x"},
        {"a.txt": "你好".encode(), "tmp/b.txt": b"x"},
        {"a.txt": "换掉".encode()},
    ]
    assert result.text == "退出码：0"
    assert saved.files == {"a.txt": "换掉".encode()}


async def test_a_new_empty_directory_is_kept_too(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """只多了一个空目录：没有文件变化可列，快照照样要存，下一次脚本才看得到它。"""
    seen: list[set[str]] = []

    async def script(_request: ExecuteRequest, workspace: Workspace) -> None:
        seen.append(set(workspace.dirs))
        workspace.dirs.add("outputs")

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        first = await rig.run()
        await rig.run()
        row = await rig.row()

    assert first.text == "退出码：0"
    assert first.data is not None and first.data["changes"] == []
    assert seen == [set(), {"outputs"}]
    assert row is not None and (row.seq, row.file_count) == (1, 0)


async def test_only_the_latest_two_snapshots_are_kept(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings, _append("log.txt")) as rig:
        for index in range(4):
            await rig.run(args=[str(index)])
        row = await rig.row()
        saved = await rig.saved()

        assert row is not None and (row.seq, row.file_count, row.run_id) == (4, 1, RUN)
        assert rig.snapshots() == [3, 4]
        assert row.size == len(rig.storage.objects[row.object_key].data)
        assert saved.files == {"log.txt": b"0\n1\n2\n3\n"}
        # 比等人确认、等人输入最长的时间多一天：别的分支可能晚一点才开始等
        longest = timedelta(minutes=test_settings.runtime_pending_timeout_max_minutes)
        assert row.expires_at - row.updated_at == longest + timedelta(days=1)
        assert session_retention(test_settings) == longest + timedelta(days=1)


async def test_using_an_unchanged_workspace_puts_off_its_expiry(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async def script(request: ExecuteRequest, workspace: Workspace) -> None:
        if request.args:
            workspace.write("a.txt", b"x")

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run(args=["write"])
        soon = utcnow() + timedelta(hours=1)
        async with pg_session_factory() as session:
            await session.execute(update(SkillWorkspaceTable).values(expires_at=soon))
            await session.commit()
        await rig.run()
        row = await rig.row()

    assert row is not None and row.seq == 1
    assert row.expires_at > soon + session_retention(test_settings) - timedelta(hours=2)


async def test_two_calls_of_a_session_run_one_after_another(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    running = 0

    async def script(request: ExecuteRequest, workspace: Workspace) -> None:
        nonlocal running
        running += 1
        assert running == 1  # 不会同时在跑
        await asyncio.sleep(0.05)
        workspace.write(f"{request.args[0]}.txt", b"x")
        running -= 1

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        async with asyncio.timeout(WAIT_SECONDS):
            results = await asyncio.gather(*(rig.run(args=[name]) for name in "abc"))
        saved = await rig.saved()
        row = await rig.row()

    assert [result.status for result in results] == ["succeeded"] * 3
    assert sorted(saved.files) == ["a.txt", "b.txt", "c.txt"]  # 后一次接着前一次的
    assert row is not None and row.seq == 3


async def test_waiting_for_the_session_ends_with_the_run(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(pg_session_factory, test_settings) as rig:
        assert rig.locks is not None
        async with rig.locks.acquire(lock_name(SESSION)), asyncio.timeout(WAIT_SECONDS):
            waited = await rig.run(ctx=rig.ctx(seconds=0.5))
            other = await rig.run(ctx=rig.ctx(session_key="step_2-1"))
        tool = await _tool(rig)

    assert _failure(waited) == ("timeout", "TOOL_TIMEOUT")
    assert other.status == "succeeded"  # 别的会话不受影响
    assert len(rig.executor.requests) == 1
    assert tool.last_call_error is None  # 运行的时间用完了，不是工具的问题


def _their_key(seq: int) -> str:
    return skill_workspace_key(RUN, SESSION, seq, "theirs")


async def _overtake(factory: Factory, seq: int) -> None:
    """另一次执行抢先写了一份：锁过期、Redis 丢了数据时会这样。"""
    now = utcnow()
    async with factory() as session:
        await session.merge(
            SkillWorkspaceTable(
                session_key=SESSION,
                run_id=RUN,
                seq=seq,
                object_key=_their_key(seq),
                size=1,
                file_count=0,
                updated_at=now,
                expires_at=now + timedelta(days=1),
            )
        )
        await session.commit()


async def test_a_workspace_written_by_another_run_is_not_replaced(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """脚本跑的时候别人写了同一个序号：别人的不动，自己传的删掉，按失败返回，说明里写已经跑过。"""
    theirs = pack(Workspace({"theirs.txt": b"x"}))

    async def script(_request: ExecuteRequest, workspace: Workspace) -> dict[str, Any]:
        workspace.write("mine.txt", b"x")
        rig.storage.upload(_their_key(1), theirs)
        await _overtake(pg_session_factory, 1)
        return {"exit_code": 0, "stdout": stream("已发布\n")}

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        result = await rig.run("publish")
        saved = await rig.saved()

    assert _failure(result) == ("failed", "TOOL_FAILED")
    assert result.error_message == (
        "脚本已经运行（退出码 0），但工作区没有存下来：工作区同时被另一次执行改了"
    )
    assert result.text == "退出码：0\n标准输出：\n已发布"
    assert result.data is not None and result.data["changes"] == []
    assert saved.files == {"theirs.txt": b"x"}
    assert rig.keys() == [_their_key(1)]


class _RacingStorage(FakeObjectStorage):
    """快照刚传完，另一次执行就更新了行；seq 是它写到的序号。"""

    factory: Factory
    seq: int

    async def put_bytes(self, key: str, data: bytes, **options: Any) -> StoredObjectInfo:
        stored = await super().put_bytes(key, data, **options)
        self.upload(_their_key(self.seq), b"theirs")
        await _overtake(self.factory, self.seq)
        return stored


@pytest.mark.parametrize("seq", [1, 5])
async def test_an_upload_that_lost_the_race_is_cleaned_up(
    pg_session_factory: Factory, test_settings: Settings, seq: int
) -> None:
    """行没写成的，刚传的对象删掉，别人的留着，序号一样也不会弄混。"""
    storage = _RacingStorage()
    storage.factory, storage.seq = pg_session_factory, seq

    async with skill_rig(
        pg_session_factory, test_settings, _append("a.txt"), storage=storage
    ) as rig:
        result = await rig.run(args=["x"])

    assert _failure(result) == ("failed", "TOOL_FAILED")
    assert rig.keys() == [_their_key(seq)]
    assert storage.objects[_their_key(seq)].data == b"theirs"


async def test_a_snapshot_that_was_recorded_after_all_is_not_deleted(
    pg_session_factory: Factory, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """提交以后答复丢了：库里记的就是刚传的那一份，不能当成没人要的删掉。"""

    async def write_then_lose(self: SkillSessions, record: Any, previous_seq: int) -> bool:
        assert await write_row(self, record, previous_seq)
        raise WorkspaceUnavailableError("库的答复丢了")

    write_row = SkillSessions._write_row
    monkeypatch.setattr(SkillSessions, "_write_row", write_then_lose)
    async with skill_rig(pg_session_factory, test_settings, _append("a.txt")) as rig:
        result = await rig.run(args=["x"])
        saved = await rig.saved()

    assert _failure(result) == ("failed", "TOOL_FAILED")
    assert saved.files == {"a.txt": b"x\n"}


async def test_an_upload_that_arrives_late_does_not_replace_a_newer_snapshot(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """上传到一半被取消，请求还在路上：晚到的写在自己的键上，后一次执行存好的不受影响，过两份就清掉。"""
    storage = LateStorage()
    async with skill_rig(
        pg_session_factory, test_settings, _append("log.txt"), storage=storage
    ) as rig:
        async with asyncio.timeout(WAIT_SECONDS):
            running = asyncio.create_task(rig.run(args=["first"]))
            await storage.stalled.wait()
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        await rig.run(args=["second"])
        late = storage.finish()
        saved = await rig.saved()
        both = rig.snapshots()
        for name in ("third", "fourth"):
            await rig.run(args=[name])

    assert saved.files == {"log.txt": b"second\n"}
    assert both == [1, 1]
    assert rig.snapshots() == [2, 3]
    assert late not in rig.storage.objects


class _UnlistableStorage(FakeObjectStorage):
    async def list_keys(self, prefix: str) -> list[str]:
        raise OSError("connection reset")


async def test_old_snapshots_that_cannot_be_listed_do_not_fail_the_script(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    async with skill_rig(
        pg_session_factory, test_settings, _append("a.txt"), storage=_UnlistableStorage()
    ) as rig:
        results = [await rig.run(args=["x"]) for _ in range(3)]

    assert [result.status for result in results] == ["succeeded"] * 3
    assert rig.snapshots() == [1, 2, 3]  # 会话过期时按目录一起删


async def test_a_run_cancelled_while_saving_leaves_no_snapshot(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """快照传到一半被取消：行没写成，对象也不留下。脚本已经跑过，照样记审计。"""
    storage = StallingStorage()
    async with skill_rig(
        pg_session_factory, test_settings, _append("a.txt"), storage=storage
    ) as rig:
        async with asyncio.timeout(WAIT_SECONDS):
            running = asyncio.create_task(rig.run("publish", args=["x"]))
            await storage.stalled.wait()
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        row = await rig.row()

    assert row is None
    assert rig.keys() == []
    (event,) = rig.audit.detached_rows
    assert event.summary["status"] == "cancelled"


@pytest.mark.parametrize(
    "bad",
    [
        b"not a snapshot",
        gzip.compress(b"x" * 1024),
        pack(Workspace({"a.txt": b"x"}))[:-4],
    ],
    ids=["不是 gzip", "不是 tar", "截断"],
)
async def test_a_bad_snapshot_is_not_kept(
    pg_session_factory: Factory, test_settings: Settings, bad: bytes
) -> None:
    async def script(request: ExecuteRequest, workspace: Workspace) -> dict[str, Any]:
        workspace.write("a.txt", b"x")
        return {"workspace": bad} if request.args else {}

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run()
        result = await rig.run(args=["bad"])
        row = await rig.row()
        saved = await rig.saved()
        again = await rig.run()

    assert _failure(result) == ("failed", "TOOL_FAILED")
    assert (result.error_message or "").startswith(
        "脚本已经运行（退出码 0），但工作区没有存下来：工作区的快照不合规："
    )
    assert row is not None and row.seq == 1
    assert saved.files == {"a.txt": b"x"}
    assert again.status == "succeeded"


@pytest.mark.parametrize(
    ("reply", "expected", "text"),
    [
        (
            failed_reply("TIMEOUT", stdout=stream("第一步\n")),
            ("timeout", "TOOL_TIMEOUT", "调用超时，脚本可能已经运行过"),
            "标准输出：\n第一步\n工作区还是执行前的样子",
        ),
        (
            failed_reply("MEMORY_LIMIT"),
            ("failed", "TOOL_FAILED", "脚本的内存用量超过上限"),
            "工作区还是执行前的样子",
        ),
        (
            failed_reply("WORKSPACE_TOO_LARGE", "工作区超出上限：文件超过 1000 个", exit_code=0),
            ("failed", "TOOL_FAILED", "工作区超出上限：文件超过 1000 个"),
            "脚本已经跑完，工作区还是执行前的样子",
        ),
        (
            failed_reply("PACKAGE_INVALID", "包不合规：不要给模型看"),
            ("failed", "TOOL_FAILED", "执行服务暂时不可用，脚本没有运行"),
            "工作区还是执行前的样子",
        ),
        (
            ExecutorFailure(ExecutorCode.SANDBOX_BUSY, "沙箱都在忙"),
            ("failed", "TOOL_FAILED", "执行服务暂时不可用，脚本没有运行"),
            "",
        ),
        (
            ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, "和工具执行服务的连接中断"),
            ("failed", "TOOL_FAILED", "执行服务没有返回结果，脚本可能已经运行过"),
            "",
        ),
    ],
    ids=["超时", "内存超限", "工作区超限", "包不合规", "沙箱占满", "连接中断"],
)
async def test_a_failed_run_leaves_the_previous_workspace(
    pg_session_factory: Factory,
    test_settings: Settings,
    reply: Any,
    expected: tuple[str, str, str],
    text: str,
) -> None:
    async def script(request: ExecuteRequest, workspace: Workspace) -> Any:
        workspace.write("a.txt", b"x")
        return reply if request.args else None

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        await rig.run()
        result = await rig.run(args=["fail"], files={"b.txt": "x"})
        saved = await rig.saved()
        row = await rig.row()

    assert (result.status, result.error_code, result.error_message) == expected
    assert result.text == text
    assert saved.files == {"a.txt": b"x"}  # 这一次的 files 也没有留下
    assert row is not None and row.seq == 1


async def test_a_cancelled_run_is_audited_and_lets_the_session_go(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    started = asyncio.Event()

    async def script(request: ExecuteRequest, _workspace: Workspace) -> None:
        if request.args:
            started.set()
            await asyncio.Event().wait()

    async with skill_rig(pg_session_factory, test_settings, script) as rig:
        async with asyncio.timeout(WAIT_SECONDS):
            running = asyncio.create_task(rig.run("publish", args=["wait"]))
            await started.wait()
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            again = await rig.run("check_video")
            row = await rig.row()

    assert again.status == "succeeded"
    assert row is None
    (event,) = rig.audit.detached_rows
    assert (event.summary["operation"], event.summary["status"]) == ("publish", "cancelled")


# ---------------------------------------------------------------- 密钥


async def test_secrets_of_every_bound_skill_are_redacted(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """技能共用工作区：一个技能的脚本写下的密钥，另一个技能的脚本、读文件、导出都不能带出去。"""

    async def script(request: ExecuteRequest, workspace: Workspace) -> dict[str, Any]:
        workspace.write(f"outputs/{OTHER_SECRET_VALUE}.txt", OTHER_SECRET_VALUE.encode())
        text = f"{request.secrets['API_KEY']} {OTHER_SECRET_VALUE}"
        return {"stdout": stream(text), "stderr": stream(text)}

    package = skill_package(config=config_schema())
    seed = {"package": package, "secrets": {"api_key": SECRET_VALUE}}
    async with skill_rig(pg_session_factory, test_settings, script, **seed) as rig:
        await seed_skill(
            pg_session_factory,
            rig.storage,
            _reporter(),
            alias="reporter",
            secrets={"api_key": OTHER_SECRET_VALUE},
            mode=CredentialMode.PER_BINDING,
        )
        ran = await rig.run()
        read = await rig.read(f"/workspace/outputs/{OTHER_SECRET_VALUE}.txt")
        exported = await rig.service.export_skill_files(rig.ctx())
        stored = rig.storage.objects[exported.files[0].object_key].data

    assert ran.text == (
        f"退出码：0\n标准输出：\n{MARKER} {MARKER}\n标准错误：\n{MARKER} {MARKER}\n"
        f"工作区的变化：\n新增 outputs/{MARKER}.txt（20 B）"
    )
    assert SECRET_VALUE not in repr(ran.data) and OTHER_SECRET_VALUE not in repr(ran.data)
    assert read.text == MARKER
    assert exported.files[0].name == f"{MARKER}.txt"
    assert stored == OTHER_SECRET_VALUE.encode()  # 文件的内容不动


async def test_a_secret_that_cannot_be_read_stops_the_script(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    """密文换成了别的行的：解不开，不带着空的密钥去跑。读工作区时跳过它。"""
    package = skill_package(config=config_schema())
    seed = {"package": package, "secrets": {"api_key": SECRET_VALUE}}
    async with skill_rig(pg_session_factory, test_settings, **seed) as rig:
        other = await seed_skill(
            pg_session_factory,
            rig.storage,
            _reporter(),
            alias="reporter",
            secrets={"api_key": OTHER_SECRET_VALUE},
        )
        await _change_tool(rig, secret_enc=other.installed.tool.secret_enc)
        ran = await rig.run()
        read = await rig.read("/workspace/none.txt")

    assert (ran.error_code, ran.error_message) == (
        "TOOL_UNAVAILABLE",
        "技能的密钥配置无法解密，请管理员重新填写",
    )
    assert read.error_code == "TOOL_ARGUMENTS_INVALID"
    assert rig.executor.requests == []


async def test_a_binding_can_bring_its_own_secret(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    package = skill_package(config=config_schema())
    seed = {"package": package, "mode": CredentialMode.PER_BINDING}
    async with skill_rig(pg_session_factory, test_settings, **seed) as rig:
        missing = await rig.run()
        async with pg_session_factory() as session:
            binding = await session.get(ToolBindingTable, rig.binding_id)
            assert binding is not None
            set_secrets(binding, {"api_key": OTHER_SECRET_VALUE})
            await session.commit()
        ran = await rig.run()

    assert missing.error_code == "TOOL_UNAVAILABLE"
    assert ran.status == "succeeded"
    assert dict(rig.executor.requests[0].secrets) == {"API_KEY": OTHER_SECRET_VALUE}
