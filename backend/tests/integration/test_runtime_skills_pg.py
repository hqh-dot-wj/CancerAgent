"""技能在真引擎里的端到端（docs/design/store-v1.md 第 10、11 节），PostgreSQL。

运行从调试接口发起：校验、编译快照、复查、执行、暂停、确认、恢复走的都是真的代码，只有模型和
toolhub 是替身。任务型投递到 worker，测试里同 execute_run 一样调 engine.start。

- 暂停前后是同一个步骤、同一次尝试、同一个工作区，说明只读一次；产出的文件记进 run_file，
  节点输出里是文件值，对象键不出现在接口和事件里；
- 下游的技能节点按库里的记录取上游的文件，从这里往下跑、单节点试跑也一样；只认发起人自己的运行
  产出的，别人的、过期的、清掉的、不存在的说的是同一句话；
- 重试、迭代的每一轮各用一个新的工作区；
- 调用多、输出长时，执行详情截短的是输出，每次调用都还在；
- 模型给的参数、脚本的输出里有库里存不下的字符，照样能暂停、恢复、跑完；
- 写好终态、发出最后的事件以后才放开工作区：成功、失败、取消、进程退出都放；暂停时、没用技能的、
  没开始过的不放；放的时候出错不影响结果。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import Graph
from app.agent.dsl.nodes.skill import SKILL_TOOL_CALLS_DEFAULT
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.core.storage import run_file_key
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.model_hub.domain import ChatRequest, ChatResponse, ModelCapability, ModelGatewayError
from app.runtime import engine as engine_module
from app.runtime.access import make_access_check
from app.runtime.deps import EXECUTE_RUN_TASK
from app.runtime.engine.files import INPUT_FILE_MISSING_MESSAGE
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from app.runtime.router import RUNTIME_API_PREFIX
from app.runtime.tables import RunFileTable, RunStepTable, RunTable
from app.toolhub.service import (
    ACTIVATE_SKILL,
    SkillExport,
    SkillInputFile,
    SkillOutputFile,
    ToolCallContext,
    ToolCallResult,
)
from tests.helpers.agent_app import (
    CHAT_MODEL,
    grant,
    graph_with_model,
    install_fake_targets,
    user_subject,
)
from tests.helpers.agent_seed import seed_agent, seed_run
from tests.helpers.knowledge_app import create_user
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.runtime_app import RuntimeTestApp, build_runtime_app
from tests.helpers.runtime_fakes import graph_of
from tests.helpers.runtime_harness_fakes import routed_response
from tests.helpers.runtime_skill_fakes import (
    PUBLISH,
    RENDER,
    STYLE,
    WEEKLY,
    run_script,
    script_result,
    scripted_hub,
    skill_call,
    style,
    tool_turn,
    weekly,
)
from tests.helpers.toolhub_fakes import FakeToolhub, output_file, skill, skill_script

pytestmark = pytest.mark.integration

WAIT_SECONDS = 5
START = {"id": "start", "type": "start"}
REPORT = output_file("rf_report", "report.pdf")
RAW = output_file("rf_raw", "data/raw.csv", mime_type="text/csv")
OUTPUTS = SkillExport("succeeded", (REPORT, RAW))


def _value(file: SkillOutputFile) -> dict[str, Any]:
    return {"id": file.id, "name": file.name, "mime_type": file.mime_type, "size": file.size}


def _source(file: SkillOutputFile) -> SkillInputFile:
    return SkillInputFile(
        name=file.name, object_key=file.object_key, size=file.size, sha256=file.sha256
    )


# ---------------------------------------------------------------- 图


def _skill_node(node_id: str, binding_id: str, **config: Any) -> dict[str, Any]:
    base = {
        "skill_binding_id": binding_id,
        "model": {"model_or_route": CHAT_MODEL},
        "instruction": "按技能说明完成任务",
    }
    return {"id": node_id, "type": "skill", "config": {**base, **config}}


def _end(**outputs: tuple[str, str]) -> dict[str, Any]:
    items = [{"name": name, "value": {"ref": list(ref)}} for name, ref in outputs.items()]
    return {"id": "end", "type": "end", "config": {"outputs": items}}


def _report_graph(**node: Any) -> Graph:
    """开始 → 写周报（weekly）→ 结束。"""
    make = {**_skill_node("make", WEEKLY), **node}
    end = _end(text=("make", "text"), files=("make", "files"))
    return graph_of(AgentKind.TASK, [START, make, end], [("start", "make"), ("make", "end")])


def _chain_graph() -> Graph:
    """写周报的产出交给下一个技能节点（style）。"""
    polish = _skill_node("polish", STYLE, files={"ref": ["make", "files"]})
    return graph_of(
        AgentKind.TASK,
        [START, _skill_node("make", WEEKLY), polish, _end(text=("polish", "text"))],
        [("start", "make"), ("make", "polish"), ("polish", "end")],
    )


def _iteration_graph() -> Graph:
    items = {"name": "topics", "type": "array[string]", "required": True}
    make = _skill_node("make", WEEKLY, instruction="{{#each.item#}}")
    each = {
        "items": {"ref": ["start", "topics"]},
        "output": {"ref": ["make", "text"]},
        "parallelism": 2,
    }
    return graph_of(
        AgentKind.TASK,
        [
            {**START, "config": {"inputs": [items]}},
            {"id": "each", "type": "iteration", "config": each},
            {**make, "parent_id": "each"},
            _end(result=("each", "output")),
        ],
        [("start", "each"), ("each", "body", "make"), ("each", "out", "end")],
    )


# ---------------------------------------------------------------- 环境


@dataclass
class WatchedToolhub(FakeToolhub):
    """放开工作区时记下那一刻库里运行的状态和已经发出的最后一个事件。

    hold 不为空时，读说明的调用等它 set 才返回，等之前设上 entered。
    """

    env: Env | None = None
    seen: list[tuple[str, str]] = field(default_factory=list)
    release_error: Exception | None = None
    hold: asyncio.Event | None = None
    entered: asyncio.Event = field(default_factory=asyncio.Event)

    async def activate_skill(self, binding_id: str, ctx: ToolCallContext) -> ToolCallResult:
        if self.hold is not None:
            self.entered.set()
            await self.hold.wait()
        return await super().activate_skill(binding_id, ctx)

    async def release_skill_sessions(self, run_id: str) -> None:
        await super().release_skill_sessions(run_id)
        assert self.env is not None
        run = await self.env.run(uuid.UUID(run_id))
        self.seen.append((run.status, (await self.env.events(run.id))[-1][0]))
        if self.release_error is not None:
            raise self.release_error


@dataclass
class Env:
    """owner 在自己的智能体上调试；智能体的绑定就是 toolhub 替身里的两个技能。"""

    rapp: RuntimeTestApp
    toolhub: WatchedToolhub
    model: FakeModelHub
    owner: UserRecord
    client: httpx.AsyncClient

    def play(self, *responses: ChatResponse) -> None:
        """模型按顺序回这些，用完以后回「好了」。"""
        self.model.chat_handler = scripted_hub(*responses).chat_handler

    async def agent(self, graph: Graph) -> AgentTable:
        async with self.rapp.factory() as session:
            agent = await seed_agent(session, owner_id=self.owner.id, kind=graph.kind, graph=graph)
            await session.commit()
        return agent

    async def submit(self, agent: AgentTable, **body: Any) -> uuid.UUID:
        """从调试接口发起；不给 mode 时是完整运行。"""
        full = {} if "mode" in body else {"inputs": {}}
        payload = {"draft_revision": agent.draft_revision, **full, **body}
        path = f"{RUNTIME_API_PREFIX}/agents/{agent.id}/debug-runs"
        response = await self.client.post(path, json=payload)
        assert response.status_code == HTTPStatus.ACCEPTED, response.text
        return uuid.UUID(response.json()["run_id"])

    async def advance(self) -> None:
        """跑到停下来：投递到队列的由 worker 执行，对话型在 api 进程的后台协程里。"""
        for task in self.rapp.queue.take():
            assert task.name == EXECUTE_RUN_TASK
            await engine_module.start(uuid.UUID(str(task.args[0])), self.rapp.runtime.deps)
        await self.rapp.settle()

    async def start(self, agent: AgentTable, **body: Any) -> uuid.UUID:
        run_id = await self.submit(agent, **body)
        await self.advance()
        return run_id

    async def approve(self, run_id: uuid.UUID) -> None:
        """批准全部待处理项，接着跑到停下来。"""
        pending = (await self.run(run_id)).state["pending"]
        decisions = [{"item_id": item["item_id"], "approved": True} for item in pending]
        response = await self.client.post(
            _url(run_id, "/confirmations"), json={"decisions": decisions}
        )
        assert response.status_code == HTTPStatus.OK, response.text
        await self.advance()

    async def run(self, run_id: uuid.UUID) -> RunTable:
        async with self.rapp.factory() as session:
            row = await session.get(RunTable, run_id)
        assert row is not None
        return row

    async def steps(self, run_id: uuid.UUID) -> list[RunStepTable]:
        async with self.rapp.factory() as session:
            stmt = select(RunStepTable).where(RunStepTable.run_id == run_id)
            return list((await session.execute(stmt)).scalars().all())

    async def step(self, run_id: uuid.UUID, node_id: str) -> RunStepTable:
        (found,) = [row for row in await self.steps(run_id) if row.node_id == node_id]
        return found

    async def files(self, run_id: uuid.UUID) -> dict[str, RunFileTable]:
        async with self.rapp.factory() as session:
            stmt = select(RunFileTable).where(RunFileTable.run_id == run_id)
            return {row.id: row for row in (await session.execute(stmt)).scalars()}

    async def events(self, run_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
        rows = await self.rapp.events.read(str(run_id), count=10_000)
        return [(row.event_type, row.data) for row in rows]

    def contexts(self) -> list[ToolCallContext]:
        """到目前为止全部技能调用的上下文：读说明、跑脚本、导入、取文件。"""
        hub = self.toolhub
        return [
            *(ctx for _binding, ctx in hub.activated),
            *(ctx for *_call, ctx in hub.calls),
            *(ctx for _files, ctx in hub.imported),
            *hub.exported,
        ]


def _url(run_id: uuid.UUID, suffix: str = "") -> str:
    return f"{RUNTIME_API_PREFIX}/runs/{run_id}{suffix}"


@pytest.fixture
async def env(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Env]:
    rapp = build_runtime_app(pg_session_factory, settings=test_settings, engine=engine_module)
    rapp.targets = install_fake_targets(monkeypatch)
    rapp.targets.add(CHAT_MODEL, capabilities=[ModelCapability.TOOL_CALL])
    toolhub = WatchedToolhub(skills={WEEKLY: weekly(), STYLE: style()})
    model = FakeModelHub()
    rapp.runtime.deps = replace(
        rapp.runtime.deps,
        model_hub=model,
        toolhub=toolhub,
        access_check=make_access_check(rapp.app.state.iam_resources, toolhub=toolhub),
    )
    owner = await create_user(rapp.factory, "owner", permissions={"agent.create"})
    await grant(rapp.factory, ResourceType.MODEL, CHAT_MODEL, user_subject(owner), Level.USE)
    built = Env(rapp, toolhub, model, owner, await rapp.login(owner))
    toolhub.env = built
    try:
        yield built
    finally:
        await rapp.aclose()


# ---------------------------------------------------------------- 暂停、恢复、产出的文件


async def test_a_paused_skill_node_keeps_its_attempt_and_workspace(env: Env) -> None:
    agent = await env.agent(_report_graph())
    env.play(
        tool_turn(run_script("c1", RENDER, args=["--week", "1"])),
        tool_turn(run_script("c2", PUBLISH), text="可以发布了。"),
        routed_response("周报已经发布。"),
    )
    env.toolhub.exports = [replace(OUTPUTS, skipped=2)]
    run_id = await env.start(agent)

    run = await env.run(run_id)
    (item,) = run.state["pending"]
    assert run.status == RunStatus.PAUSED.value
    assert (item["tool"]["skill"], item["tool"]["operation"]) == ("weekly", PUBLISH)
    paused = await env.step(run_id, "make")
    assert (paused.status, paused.attempt) == (StepStatus.PAUSED.value, 1)
    # 批准以后还要接着用这个工作区：不取文件，也不放开
    assert (env.toolhub.exported, env.toolhub.released) == ([], [])

    await env.approve(run_id)
    run = await env.run(run_id)
    assert run.status == RunStatus.SUCCEEDED.value
    assert run.outputs == {
        "text": "可以发布了。周报已经发布。",
        "files": [_value(REPORT), _value(RAW)],
    }
    step = await env.step(run_id, "make")
    assert (step.id, step.status, step.attempt) == (paused.id, StepStatus.SUCCEEDED.value, 1)
    assert step.output == run.outputs
    assert step.detail is not None
    assert (step.detail["harness"], step.detail["files_skipped"]) == ("agent-loop/2", 2)
    assert [call[1:3] for call in env.toolhub.calls] == [
        (RENDER, {"args": ["--week", "1"]}),
        (PUBLISH, {}),
    ]
    # 说明、两个脚本、取文件各一次，都在同一个工作区里
    contexts = env.contexts()
    assert len(contexts) == 4
    assert {(ctx.run_id, ctx.step_id, ctx.session_key) for ctx in contexts} == {
        (str(run_id), str(step.id), f"{step.id}-1")
    }
    assert env.toolhub.released == [str(run_id)]
    assert env.toolhub.seen == [("succeeded", "run.end")]


async def test_produced_files_are_recorded_and_their_keys_stay_inside(env: Env) -> None:
    agent = await env.agent(_report_graph())
    env.play(tool_turn(run_script("c1", RENDER)))
    env.toolhub.exports = [OUTPUTS]
    run_id = await env.start(agent)

    step, rows = await env.step(run_id, "make"), await env.files(run_id)
    assert set(rows) == {REPORT.id, RAW.id}
    for file in (REPORT, RAW):
        row = rows[file.id]
        assert (row.name, row.mime_type, row.size) == (file.name, file.mime_type, file.size)
        assert (row.sha256, row.object_key) == (file.sha256, file.object_key)
        assert (row.step_id, row.purged_at) == (step.id, None)
        kept = timedelta(days=env.rapp.settings.runtime_run_file_retention_days)
        assert row.expires_at - row.created_at == kept

    shown = [
        (await env.client.get(_url(run_id))).text,
        (await env.client.get(_url(run_id, f"/steps/{step.id}"))).text,
        (await env.client.get(_url(run_id, "/variables"))).text,
        json.dumps(await env.events(run_id), ensure_ascii=False),
    ]
    for text in shown[:3]:
        assert REPORT.id in text
    assert [key for key in (REPORT.object_key, RAW.object_key) if key in "".join(shown)] == []


async def test_a_retry_gets_a_new_workspace(env: Env) -> None:
    policy = {"retry": {"max_retries": 1, "interval_ms": 100}}
    agent = await env.agent(_report_graph(error_policy=policy))
    done = routed_response("写好了")
    env.play(tool_turn(run_script("c1", RENDER)), done, tool_turn(run_script("c1", RENDER)), done)
    failed = SkillExport("failed", (), error_code="TOOL_FAILED", error_message="取不出文件")
    env.toolhub.exports = [failed, OUTPUTS]
    run_id = await env.start(agent)

    assert (await env.run(run_id)).status == RunStatus.SUCCEEDED.value
    step = await env.step(run_id, "make")
    assert step.attempt == 2
    keys = [f"{step.id}-1", f"{step.id}-2"]
    assert [ctx.session_key for _binding, ctx in env.toolhub.activated] == keys
    assert [ctx.session_key for *_call, ctx in env.toolhub.calls] == keys
    assert [ctx.session_key for ctx in env.toolhub.exported] == keys
    assert set(await env.files(run_id)) == {REPORT.id, RAW.id}


async def test_every_round_has_its_own_workspace(env: Env) -> None:
    # 迭代里不能暂停：换成没有副作用的技能
    env.toolhub.skills = {WEEKLY: skill(WEEKLY, "weekly", skill_script(WEEKLY, RENDER))}
    agent = await env.agent(_iteration_graph())

    def reply(request: ChatRequest) -> ChatResponse:
        if request.messages[-1].role == "tool":
            return routed_response(f"{request.messages[1].plain_text()}写好了")
        return tool_turn(run_script("c1", RENDER))

    env.model.chat_handler = reply
    topics = ["一", "二", "三"]
    env.toolhub.exports = [
        SkillExport("succeeded", (output_file(f"rf_{index}"),)) for index in range(len(topics))
    ]
    run_id = await env.start(agent, inputs={"topics": topics})

    run = await env.run(run_id)
    assert (run.status, run.outputs) == (
        RunStatus.SUCCEEDED.value,
        {"result": [f"{topic}写好了" for topic in topics]},
    )
    rounds = [row for row in await env.steps(run_id) if row.node_id == "make"]
    exported = env.toolhub.exported
    assert {ctx.session_key for ctx in exported} == {f"{row.id}-1" for row in rounds}
    # 每一轮的文件记在自己那一步上
    rows = await env.files(run_id)
    assert {file_id: str(row.step_id) for file_id, row in rows.items()} == {
        f"rf_{index}": ctx.step_id for index, ctx in enumerate(exported)
    }


async def test_verbose_scripts_keep_every_call_in_the_detail(env: Env) -> None:
    """默认上限的调用都写满输出，合计远超 64 KiB：截短的是输出，每次的状态、退出码都还在。"""
    long = "a" * 5000
    env.toolhub.results[WEEKLY, RENDER] = script_result(long, exit_code=3, stderr=long)
    call_ids = [f"c{index}" for index in range(SKILL_TOOL_CALLS_DEFAULT)]
    env.play(tool_turn(*(run_script(call_id, RENDER) for call_id in call_ids)))
    run_id = await env.start(await env.agent(_report_graph()))

    assert (await env.run(run_id)).status == RunStatus.SUCCEEDED.value
    step = await env.step(run_id, "make")
    detail = (await env.client.get(_url(run_id, f"/steps/{step.id}"))).json()["detail"]
    assert len(json.dumps(detail).encode()) <= env.rapp.settings.runtime_step_io_max_bytes
    assert detail["harness"] == "agent-loop/2"
    assert [call["call_id"] for call in detail["tool_calls"]] == call_ids
    for call in detail["tool_calls"]:
        ran = call["skill"]
        assert (call["status"], ran["exit_code"]) == ("succeeded", 3)
        assert (ran["stdout_truncated"], ran["stderr_truncated"]) == (True, True)
        assert ran["stdout"].startswith("a" * 500)


async def test_characters_the_database_cannot_store_do_not_stop_a_run(env: Env) -> None:
    """NUL 和孤立的代理字符：参数里有的不拿去跑，输出里的换掉；现场、事件、详情都写得进去。"""
    env.toolhub.results[WEEKLY, RENDER] = script_result("第一页\x00\ud83d")
    env.play(
        tool_turn(run_script("c1", PUBLISH, args=["a\x00"], files={"a.md": "草稿\ud83d"})),
        tool_turn(run_script("c2", RENDER), run_script("c3", PUBLISH)),
    )
    run_id = await env.start(await env.agent(_report_graph()))
    assert (await env.run(run_id)).status == RunStatus.PAUSED.value
    await env.approve(run_id)

    assert (await env.run(run_id)).status == RunStatus.SUCCEEDED.value
    assert [call[1:3] for call in env.toolhub.calls] == [(RENDER, {}), (PUBLISH, {})]
    detail = (await env.step(run_id, "make")).detail
    assert detail is not None
    refused, rendered, published = detail["tool_calls"]
    assert refused["error"]["code"] == RunErrorCode.TOOL_ARGUMENTS_INVALID.value
    assert (refused["skill"]["args"], refused["skill"]["files"]) == (["a\ufffd"], ["a.md"])
    assert rendered["skill"]["stdout"] == "第一页\ufffd\ufffd"
    assert published["status"] == "succeeded"
    calls = [data for name, data in await env.events(run_id) if name == "tool.call"]
    assert [data["call_id"] for data in calls] == ["c1", "c2", "c3"]


# ---------------------------------------------------------------- 取输入文件


async def test_downstream_nodes_read_the_recorded_files(env: Env) -> None:
    agent = await env.agent(_chain_graph())
    env.play(tool_turn(run_script("c1", RENDER)))
    env.toolhub.exports = [OUTPUTS]
    expected = (_source(REPORT), _source(RAW))
    base = await env.start(agent)
    polish = await env.step(base, "polish")
    ((files, ctx),) = env.toolhub.imported
    assert (files, ctx.session_key) == (expected, f"{polish.id}-1")
    message = env.model.chat_calls[-1].messages[-1].plain_text()
    assert message == (
        "按技能说明完成任务\n\n输入文件已经放进工作区：\n"
        "- /workspace/inputs/report.pdf（application/pdf，1.0 KB）\n"
        "- /workspace/inputs/data/raw.csv（text/csv，1.0 KB）"
    )

    # 从这里往下跑：沿用的是基准运行产出的文件
    rerun = await env.start(agent, mode="from_node", node_id="polish", base_run_id=str(base))
    assert {row.node_id for row in await env.steps(rerun)} == {"polish", "end"}
    # 单节点试跑：文件值是手填的，除了 id 都不信
    typed = [{**_value(file), "name": "x", "object_key": "runs/x"} for file in (REPORT, RAW)]
    trial = await env.start(
        agent, mode="single_node", node_id="polish", node_inputs={"make.files": typed}
    )
    assert [files for files, _ctx in env.toolhub.imported] == [expected] * 3
    for run_id in (base, rerun, trial):
        assert (await env.run(run_id)).status == RunStatus.SUCCEEDED.value
    assert env.toolhub.released == [str(run_id) for run_id in (base, rerun, trial)]


async def _stored(env: Env, agent: AgentTable, *, by: str, **overrides: Any) -> dict[str, Any]:
    """by 发起过一次运行，留下一个文件；返回它的文件值。"""
    async with env.rapp.factory() as session:
        run = await seed_run(session, agent, created_by=by, status=RunStatus.SUCCEEDED)
        file_id = f"rf_{uuid.uuid4().hex}"
        file = replace(REPORT, id=file_id, object_key=run_file_key(str(run.id), file_id))
        row = {
            **_value(file),
            "run_id": run.id,
            "step_id": uuid.uuid4(),
            "sha256": file.sha256,
            "object_key": file.object_key,
            "expires_at": datetime.now(UTC) + timedelta(days=1),
            **overrides,
        }
        session.add(RunFileTable(**row))
        await session.commit()
    return _value(file)


@pytest.mark.parametrize("case", ["others", "expired", "purged", "missing", "malformed"])
async def test_only_files_from_the_initiators_runs_are_accepted(env: Env, case: str) -> None:
    agent = await env.agent(_chain_graph())
    mine, now = await _stored(env, agent, by=env.owner.id), datetime.now(UTC)
    if case == "others":
        other = await create_user(env.rapp.factory, "other")
        value = await _stored(env, agent, by=other.id)
    elif case == "expired":
        value = await _stored(env, agent, by=env.owner.id, expires_at=now - timedelta(seconds=1))
    elif case == "purged":
        value = await _stored(env, agent, by=env.owner.id, purged_at=now)
    else:
        value = {**mine, "id": "rf_gone" if case == "missing" else {"not": "an id"}}

    def trial(*values: dict[str, Any]) -> dict[str, Any]:
        inputs = {"make.files": list(values)}
        return {"mode": "single_node", "node_id": "polish", "node_inputs": inputs}

    # 有一个取不到就都不导入，也不说是哪一种原因
    run = await env.run(await env.start(agent, **trial(mine, value)))
    assert (run.status, run.error_node_id) == (RunStatus.FAILED.value, "polish")
    assert (run.error_code, run.error_message) == (
        RunErrorCode.TOOL_FAILED.value,
        INPUT_FILE_MISSING_MESSAGE,
    )
    assert (env.toolhub.imported, env.model.chat_calls) == ([], [])

    allowed = await env.run(await env.start(agent, **trial(mine)))
    assert allowed.status == RunStatus.SUCCEEDED.value


# ---------------------------------------------------------------- 智能体节点


async def test_an_agent_node_uses_skills_inside_a_chat(env: Env) -> None:
    agent = await env.agent(graph_with_model(AgentKind.CHAT, skill_binding_ids=[WEEKLY, STYLE]))
    env.play(
        tool_turn(skill_call("c1", ACTIVATE_SKILL, skill="weekly")),
        tool_turn(run_script("c2", PUBLISH)),
        routed_response("周报已经发布"),
    )
    env.toolhub.exports = [OUTPUTS]
    run_id = await env.start(agent, inputs={"query": "发布周报"})
    assert (await env.run(run_id)).status == RunStatus.PAUSED.value
    assert env.toolhub.released == []
    await env.approve(run_id)

    run = await env.run(run_id)
    assert (run.status, run.answer) == (RunStatus.SUCCEEDED.value, "周报已经发布")
    step = await env.step(run_id, "agent")
    assert step.output == {
        "text": "周报已经发布",
        "citations": [],
        "files": [_value(REPORT), _value(RAW)],
    }
    contexts = env.contexts()
    assert len(contexts) == 3
    assert {ctx.session_key for ctx in contexts} == {f"{step.id}-1"}
    system = env.model.chat_calls[0].messages[0].plain_text()
    assert [name for name in ("weekly", "style") if f"<name>{name}</name>" in system] == [
        "weekly",
        "style",
    ]
    skills = [data["skill"] for name, data in await env.events(run_id) if name == "tool.call"]
    assert [(item["action"], item["name"], item["script"]) for item in skills] == [
        ("activate", "weekly", None),
        ("run", "weekly", PUBLISH),
    ]
    assert env.toolhub.seen == [("succeeded", "run.end")]


# ---------------------------------------------------------------- 放开工作区


async def test_failed_runs_release_after_the_error_is_out(env: Env) -> None:
    def refuse(_request: ChatRequest) -> ChatResponse:
        raise ModelGatewayError(status_code=400, code="MODEL_BAD_REQUEST", title="参数被拒")

    env.model.chat_handler = refuse
    run_id = await env.start(await env.agent(_report_graph()))
    assert env.toolhub.released == [str(run_id)]
    assert env.toolhub.seen == [("failed", "run.error")]


async def test_cancelling_a_paused_run_releases(env: Env) -> None:
    env.play(tool_turn(run_script("c1", PUBLISH)))
    run_id = await env.start(await env.agent(_report_graph()))
    assert env.toolhub.released == []
    response = await env.client.post(_url(run_id, "/cancel"))
    assert response.status_code == HTTPStatus.ACCEPTED
    assert env.toolhub.released == [str(run_id)]
    assert env.toolhub.seen == [("cancelled", "run.end")]


async def test_runs_that_cannot_be_resumed_release(env: Env) -> None:
    """现场读不回来，一个节点都没接着跑就失败：手头没有快照，从库里读出来再放开。"""
    env.play(tool_turn(run_script("c1", PUBLISH)))
    run_id = await env.start(await env.agent(_report_graph()))
    async with env.rapp.factory() as session:
        row = await session.get_one(RunTable, run_id)
        row.state = {**row.state, "pool": None}
        await session.commit()
    await env.approve(run_id)
    run = await env.run(run_id)
    assert (run.status, run.error_code) == ("failed", RunErrorCode.INTERNAL_ERROR.value)
    assert env.toolhub.calls == []
    assert env.toolhub.released == [str(run_id)]
    assert env.toolhub.seen == [("failed", "run.error")]


async def _running_chat(env: Env) -> uuid.UUID:
    """一次对话型的运行，停在读技能说明的地方。"""
    env.toolhub.hold = asyncio.Event()
    env.play(tool_turn(skill_call("c1", ACTIVATE_SKILL, skill="weekly")))
    agent = await env.agent(graph_with_model(AgentKind.CHAT, skill_binding_ids=[WEEKLY]))
    run_id = await env.submit(agent, inputs={"query": "发布周报"})
    await asyncio.wait_for(env.toolhub.entered.wait(), WAIT_SECONDS)
    return run_id


async def test_cancelling_a_running_run_releases_once(env: Env) -> None:
    run_id = await _running_chat(env)
    response = await env.client.post(_url(run_id, "/cancel"))
    assert response.status_code == HTTPStatus.ACCEPTED
    await env.rapp.settle()
    assert env.toolhub.released == [str(run_id)]
    assert env.toolhub.seen == [("cancelled", "run.end")]


async def test_runs_cut_off_by_a_shutdown_release(env: Env) -> None:
    run_id = await _running_chat(env)
    # 排空超时，后台协程被取消，引擎自己标为中断
    assert await env.rapp.tasks.drain(timeout_seconds=0.01) == 1
    assert env.toolhub.released == [str(run_id)]
    assert env.toolhub.seen == [("interrupted", "run.error")]


async def test_runs_that_never_opened_a_workspace_release_nothing(env: Env) -> None:
    waiting = await env.submit(await env.agent(_report_graph()))
    assert (await env.client.post(_url(waiting, "/cancel"))).status_code == HTTPStatus.ACCEPTED
    plain = await env.start(await env.agent(graph_with_model()), inputs={"query": "你好"})
    # 排着队的消息照样送到 worker，认领不到
    assert (await env.run(waiting)).status == RunStatus.CANCELLED.value
    assert (await env.run(plain)).status == RunStatus.SUCCEEDED.value
    assert env.toolhub.released == []


async def test_a_failing_release_does_not_change_the_run(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    env.toolhub.release_error = RuntimeError("executor 连不上")
    run_id = await env.start(await env.agent(_report_graph()))
    run = await env.run(run_id)
    assert (run.status, run.error_code) == (RunStatus.SUCCEEDED.value, None)
    assert (await env.events(run_id))[-1][0] == "run.end"
    assert "没能放开技能的工作区" in caplog.text
