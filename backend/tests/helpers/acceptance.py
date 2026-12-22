"""M2.1 验收测试的环境（docs/design/agent-v1.md 第 22 节）：真引擎、真检索、假模型。

在 tests/helpers/runtime_app.py 的测试应用上换掉三样：

- 引擎用 app.runtime.engine（REAL_ENGINE），不用 FakeEngine；
- EngineDeps 按 app/runtime/deps.py 的 build_engine_deps 装配：模型中心、检索的门面就是生产的
  SessionModelHub、SessionRetrieval，检索服务是真的 RetrievalService（PostgreSQL + pgvector）。
  门面里拿模型中心服务的 build_model_hub_service 换成返回 PacedModelHub，只有模型是假的；
- 模型和路由的描述用 FakeTargets（同 agent_app），登记了 CHAT_MODEL。

流式输出的节奏由 StreamGate 控制：每段正文要等它作为 delta 事件写进事件流，模型才生成下一段。
这样一段一条 delta，条数和内容都可预期；回复节点要是等模型说完才推送，就等不到，按超时失败。
事件流换成 WatchedEventStream（同一个 FakeAsyncRedis），每写进一条事件就通知 StreamGate。

LiveEvents 按 ASGI 直接调事件流接口，帧按到达的先后记下：httpx 的 ASGITransport 要等整个响应结束
才返回，看不出事件是不是边生成边推送的。FakeAsyncRedis 的 XREAD 不阻塞，运行没结束时事件流接口
会空转（每一轮在 is_disconnected 处让出一次事件循环），所以只在要看到达先后的地方用它；
别的地方等运行结束以后再经 httpx 读（AcceptanceStack.trace）。

任务型的调试运行由 api 进程投递到 runtime 队列（RecordingTaskQueue 只记下）。run_queued() 按 worker
的路径执行：任务函数 execute_run 解析参数后交给 run_runtime_task，后者本来在 worker 的常驻事件循环
里跑协程，测试已经在事件循环里了，就换成收下协程、在当前循环里 await；上下文按 worker_engine_deps
的方式装配（资源解析器是 worker_resource_registry()，全部模块）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from types import TracebackType
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import Message, Scope

from app.agent.dsl import Graph
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.core.redis import AsyncRedisLike, RunEventStream
from app.iam.permissions import Level, ResourceType
from app.iam.ports import UserRecord
from app.model_hub.domain import ChatRequest, ChatResponse, ChatStreamEvent
from app.model_hub.service import ModelHubDeps
from app.runtime import deps as runtime_deps
from app.runtime import tasks
from app.runtime.deps import (
    REAL_ENGINE,
    ApiRuntime,
    RuntimeWorkerContext,
    build_engine_deps,
    worker_resource_registry,
)
from app.runtime.engine.events import TERMINAL_EVENTS, RunEventName
from app.runtime.router import RUNTIME_API_PREFIX
from tests.helpers.agent_app import CHAT_MODEL, grant, install_fake_targets, user_subject
from tests.helpers.agent_seed import seed_agent
from tests.helpers.knowledge_app import create_user
from tests.helpers.knowledge_fakes import FakeModelHub, SentTask, chat_response
from tests.helpers.knowledge_retrieval_corpus import DIMS, add_document
from tests.helpers.knowledge_seed import seed_kb
from tests.helpers.model_hub_seed import CIPHER
from tests.helpers.runtime_app import RuntimeTestApp, build_runtime_app
from tests.helpers.toolhub_fakes import UnusedToolhub

__all__ = [
    "LIVE_WAIT_SECONDS",
    "SPACE_ID",
    "AcceptanceStack",
    "Corpus",
    "LiveEvents",
    "PacedModelHub",
    "RunTrace",
    "SseFrame",
    "StreamGate",
    "WatchedEventStream",
    "build_acceptance_stack",
    "delta_texts",
    "echoing",
    "has_ended",
    "named",
    "parse_frames",
    "replying",
    "run_path",
]

# 测试的知识库都建在这个向量空间里：同一空间的两个库共用一路向量检索，隔离只靠检索范围
SPACE_ID = 1
LIVE_WAIT_SECONDS = 10.0
DEFAULT_REPLY = "好的"
# 直接读 Redis Stream 时一次读完：一次运行的事件远少于这个数
READ_ALL = 10_000

ChatHandler = Callable[[ChatRequest], ChatResponse]
# 流式输出每发一段正文就 await 一次：(请求, 已经发了几段)
Pace = Callable[[ChatRequest, int], Awaitable[None]]
WorkerJob = Callable[[RuntimeWorkerContext], Awaitable[object]]


# ---------------------------------------------------------------- 假模型


@dataclass
class PacedModelHub(FakeModelHub):
    """FakeModelHub 加上流式输出的节奏：每发一段正文，等 pace 返回再发下一段。

    pieces 按顺序记下流式发出去的每段正文（所有请求合在一起）。
    """

    pace: Pace | None = None
    pieces: list[str] = field(default_factory=list)

    async def chat_stream(self, request: ChatRequest) -> AsyncIterator[ChatStreamEvent]:
        sent = 0
        async for event in super().chat_stream(request):
            yield event
            if event.kind != "text.delta":
                continue
            sent += 1
            self.pieces.append(event.text_delta or "")
            if self.pace is not None:
                await self.pace(request, sent)


def replying(text: str) -> ChatHandler:
    """总回这段文字；流式时按 stream_chunk_chars 切段。"""

    def handle(request: ChatRequest) -> ChatResponse:
        return chat_response(text, model=request.model_or_route)

    return handle


def echoing(prefix: str) -> ChatHandler:
    """回「前缀 + 最后一条消息的正文」：最后一条是这一轮的问题，回复能对上这次运行的输入。"""

    def handle(request: ChatRequest) -> ChatResponse:
        question = request.messages[-1].plain_text()
        return chat_response(prefix + question, model=request.model_or_route)

    return handle


class WatchedEventStream(RunEventStream):
    """每写进一条事件就设上 published，等事件的一方（StreamGate）不用轮询。"""

    def __init__(self, client: AsyncRedisLike) -> None:
        super().__init__(client)
        self.published = asyncio.Event()

    async def publish(self, run_id: str, event_type: str, data: dict[str, Any]) -> str:
        entry_id = await super().publish(run_id, event_type, data)
        self.published.set()
        return entry_id


@dataclass
class StreamGate:
    """PacedModelHub.pace：第 n 段正文作为第 n 条 delta 写进运行的事件流以后，模型才发下一段。

    发完 hold_after 段停住（设上 holding），等测试设上 release 再往下发。
    等不到推送时记进 stalled 并抛错（模型调用随之失败），测试先查 stalled，失败信息更直接。
    """

    events: WatchedEventStream
    hold_after: int | None = None
    holding: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    stalled: list[int] = field(default_factory=list)

    async def __call__(self, request: ChatRequest, sent: int) -> None:
        run_id = request.attribution.run_id
        assert run_id is not None, "运行时的模型调用应当带上运行 id"
        await self._pushed(run_id, sent)
        if sent == self.hold_after:
            self.holding.set()
            await self.release.wait()

    async def _pushed(self, run_id: str, count: int) -> None:
        published = self.events.published
        try:
            async with asyncio.timeout(LIVE_WAIT_SECONDS):
                while True:
                    # 先清再数：数的时候写进来的事件会再设上它，不会漏
                    published.clear()
                    if await self._deltas(run_id) >= count:
                        return
                    await published.wait()
        except TimeoutError:
            self.stalled.append(count)
            raise AssertionError(f"第 {count} 段正文生成以后，事件流里等不到对应的 delta") from None

    async def _deltas(self, run_id: str) -> int:
        events = await self.events.read(run_id, count=READ_ALL)
        return sum(1 for event in events if event.event_type == RunEventName.DELTA.value)


# ---------------------------------------------------------------- 事件流


@dataclass(frozen=True, slots=True)
class SseFrame:
    id: str
    event: str
    data: dict[str, Any]


def parse_frames(body: str) -> list[SseFrame]:
    """SSE 正文拆成帧：注释行（: ping）跳过，末尾还没收完的半帧不算。"""
    end = body.rfind("\n\n")
    frames: list[SseFrame] = []
    for block in body[:end].split("\n\n") if end >= 0 else ():
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if line and not line.startswith(":"):
                key, _, value = line.partition(": ")
                fields[key] = value
        if "event" in fields:
            data = json.loads(fields["data"])
            frames.append(SseFrame(id=fields.get("id", ""), event=fields["event"], data=data))
    return frames


def named(frames: Iterable[SseFrame], event: RunEventName) -> list[dict[str, Any]]:
    """某一种事件的 data，按到达的先后。"""
    return [frame.data for frame in frames if frame.event == event.value]


def delta_texts(frames: Iterable[SseFrame]) -> list[str]:
    return [data["text"] for data in named(frames, RunEventName.DELTA)]


def has_ended(frames: Iterable[SseFrame]) -> bool:
    """收到了终态事件（run.end 或 run.error）。"""
    return any(frame.event in TERMINAL_EVENTS for frame in frames)


def run_path(run_id: str, suffix: str = "") -> str:
    return f"{RUNTIME_API_PREFIX}/runs/{run_id}{suffix}"


def _names(frames: Iterable[SseFrame]) -> list[str]:
    return [frame.event for frame in frames]


class LiveEvents:
    """订阅一次运行的事件流，帧按到达的先后记下；用法见 AcceptanceStack.live。"""

    def __init__(self, app: FastAPI, path: str, headers: list[tuple[bytes, bytes]]) -> None:
        self._app = app
        self._scope: Scope = {
            "type": "http",
            # 2.4 起服务器不必另起协程监听断开，StreamingResponse 只管往外发
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
        }
        self.status: int | None = None
        self._body = bytearray()
        self._arrived = asyncio.Event()
        self._gone = asyncio.Event()  # 客户端断开
        self._requested = False
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> LiveEvents:
        self._task = asyncio.create_task(self._serve(), name="live-run-events")
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """还没关就按客户端断开处理；事件流接口下一轮看到断开就退出，等不到再取消。"""
        task = self._task
        if task is None:
            return
        if not task.done():
            self._gone.set()
            await asyncio.wait({task}, timeout=LIVE_WAIT_SECONDS)
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # 取走异常，免得事件循环报「没人取」；正常路径在 closed() 里抛过

    def frames(self) -> list[SseFrame]:
        return parse_frames(self._body.decode("utf-8"))

    async def until(self, predicate: Callable[[list[SseFrame]], bool]) -> list[SseFrame]:
        """等到收到的帧满足条件；事件流先关了、或者等太久都算失败。"""
        task = self._require_task()
        try:
            async with asyncio.timeout(LIVE_WAIT_SECONDS):
                while not predicate(frames := self.frames()):
                    if task.done():
                        raise AssertionError(f"事件流已关闭，条件没有满足：{_names(frames)}")
                    self._arrived.clear()
                    await self._arrived.wait()
        except TimeoutError:
            raise AssertionError(f"等不到满足条件的事件：{_names(self.frames())}") from None
        return frames

    async def closed(self) -> list[SseFrame]:
        """等事件流接口发完终态事件自己关闭；接口里抛的异常从这里抛出。"""
        task = self._require_task()
        done, _ = await asyncio.wait({task}, timeout=LIVE_WAIT_SECONDS)
        assert done, f"事件流接口没有关闭：{_names(self.frames())}"
        task.result()
        return self.frames()

    def _require_task(self) -> asyncio.Task[None]:
        assert self._task is not None, "要在 async with 里用"
        return self._task

    async def _serve(self) -> None:
        try:
            await self._app(self._scope, self._receive, self._send)
        finally:
            self._arrived.set()

    async def _receive(self) -> Message:
        if not self._requested:
            self._requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            self.status = int(message["status"])
        elif message["type"] == "http.response.body":
            self._body.extend(message.get("body", b""))
        self._arrived.set()


# ---------------------------------------------------------------- 一次运行看得到的产物


@dataclass(frozen=True)
class Corpus:
    """灌进一个知识库的一份文档：id 都写成字符串，和接口、事件里的写法一致。"""

    kb_id: str
    document_id: str
    document_name: str
    paragraph_ids: tuple[str, ...]
    contents: tuple[str, ...]


@dataclass(frozen=True)
class RunTrace:
    """一次运行结束以后经接口看得到的产物，加上这次运行里模型收到的请求。"""

    run: dict[str, Any]  # GET /runs/{id}
    frames: list[SseFrame]  # GET /runs/{id}/events，从头读
    steps: dict[str, dict[str, Any]]  # 节点 id → 步骤详情（M2.1 每个节点最多跑一次）
    requests: list[ChatRequest]  # 这次运行的全部对话请求，流式的也在里面
    streamed: list[ChatRequest]  # 其中流式的

    def events(self, event: RunEventName) -> list[dict[str, Any]]:
        return named(self.frames, event)

    @property
    def end(self) -> dict[str, Any]:
        """run.end 的 data：它必须是最后一帧，事件流发完它就关。"""
        assert self.frames, "事件流是空的"
        last = self.frames[-1]
        assert last.event == RunEventName.RUN_END.value, (last.event, last.data)
        return last.data

    def prompt(self) -> str:
        """模型收到的全部消息的正文。"""
        return "\n".join(
            message.plain_text() for request in self.requests for message in request.messages
        )

    def dump(self) -> str:
        """全部产物拼成一段文本：查别的库的 id、正文有没有从哪里漏出来。"""
        payload = {
            "run": self.run,
            "events": [frame.data for frame in self.frames],
            "steps": self.steps,
            "prompt": self.prompt(),
        }
        return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------- 整套环境


@dataclass
class AcceptanceStack:
    app: RuntimeTestApp
    events: WatchedEventStream  # 就是 app.events，类型更具体
    model: PacedModelHub
    model_hub_deps: ModelHubDeps
    monkeypatch: pytest.MonkeyPatch

    @property
    def factory(self) -> async_sessionmaker[AsyncSession]:
        return self.app.factory

    async def debugger(self, username: str = "builder") -> UserRecord:
        """能新建、调试自己的智能体，能用 CHAT_MODEL 的人。"""
        user = await create_user(self.factory, username, permissions={"agent.create"})
        await grant(self.factory, ResourceType.MODEL, CHAT_MODEL, user_subject(user), Level.USE)
        return user

    async def knowledge_base(
        self, user: UserRecord, contents: Sequence[str], *, name: str
    ) -> Corpus:
        """在 SPACE_ID 里新建一个库，放一份文档（每条内容一段），给 user 使用权。"""
        async with self.factory() as session:
            kb = await seed_kb(session, name=name, space_id=SPACE_ID)
            await session.commit()
        document_name = f"{name}.txt"
        seeded = await add_document(self.factory, self.model, kb.id, contents, name=document_name)
        kb_id = str(kb.id)
        await grant(self.factory, ResourceType.KNOWLEDGE_BASE, kb_id, user_subject(user), Level.USE)
        return Corpus(
            kb_id=kb_id,
            document_id=str(seeded.document_id),
            document_name=document_name,
            paragraph_ids=tuple(str(paragraph) for paragraph in seeded.paragraph_ids),
            contents=tuple(contents),
        )

    async def agent(self, owner: UserRecord, graph: Graph, *, name: str) -> AgentTable:
        """草稿就是这张图，revision 为 1。"""
        async with self.factory() as session:
            agent = await seed_agent(
                session, owner_id=owner.id, kind=graph.kind, graph=graph, name=name
            )
            await session.commit()
        return agent

    async def login(self, user: UserRecord) -> httpx.AsyncClient:
        return await self.app.login(user)

    async def start(
        self, client: httpx.AsyncClient, agent: AgentTable, inputs: dict[str, Any]
    ) -> str:
        """发起一次调试运行（完整运行），返回运行 id。"""
        body = {"draft_revision": agent.draft_revision, "inputs": inputs}
        path = f"{RUNTIME_API_PREFIX}/agents/{agent.id}/debug-runs"
        response = await client.post(path, json=body)
        assert response.status_code == HTTPStatus.ACCEPTED, response.text
        return str(response.json()["run_id"])

    def pace_stream(self, *, hold_after: int | None = None) -> StreamGate:
        """之后的流式输出都按 StreamGate 的节奏发。"""
        gate = StreamGate(self.events, hold_after=hold_after)
        self.model.pace = gate
        return gate

    async def trace(self, client: httpx.AsyncClient, run_id: str) -> RunTrace:
        """等后台协程里的运行跑完，再经接口读运行详情、事件流和每个步骤的详情。"""
        await self.app.settle()
        detail = await _get_ok(client, run_path(run_id))
        events = await _get_ok(client, run_path(run_id, "/events"))
        steps: dict[str, dict[str, Any]] = {}
        for step in (await _get_ok(client, run_path(run_id, "/steps"))).json():
            response = await _get_ok(client, run_path(run_id, f"/steps/{step['id']}"))
            steps[step["node_id"]] = response.json()
        return RunTrace(
            run=detail.json(),
            frames=parse_frames(events.text),
            steps=steps,
            requests=_of_run(self.model.chat_calls, run_id),
            streamed=_of_run(self.model.stream_calls, run_id),
        )

    @asynccontextmanager
    async def live(self, user: UserRecord, run_id: str) -> AsyncIterator[LiveEvents]:
        """以 user 的身份订阅事件流（从头读），退出时还没关就按客户端断开处理。"""
        token, _ = await self.app.sessions.create_session(user.id, ip=None, user_agent=None)
        cookie = f"{self.app.settings.resolved_session_cookie_name()}={token}"
        headers = [
            (b"host", b"testserver"),
            (b"accept", b"text/event-stream"),
            (b"x-requested-with", b"fetch"),
            (b"cookie", cookie.encode("latin-1")),
        ]
        async with LiveEvents(self.app.app, run_path(run_id, "/events"), headers) as events:
            yield events

    def worker_context(self) -> RuntimeWorkerContext:
        """和 worker_engine_deps 一样装配，只是数据库、Redis 用测试的，模型中心是替身。"""
        deps = build_engine_deps(
            settings=self.app.settings,
            factory=self.factory,
            events=self.events,
            model_hub=self.model_hub_deps,
            toolhub=UnusedToolhub(),
            resources=worker_resource_registry(),
        )
        return RuntimeWorkerContext(deps=deps, engine=REAL_ENGINE)

    async def run_queued(self) -> list[SentTask]:
        """取出投递到队列的任务，按 worker 收到消息以后的路径执行完，返回取出的任务。"""
        jobs: list[WorkerJob] = []
        self.monkeypatch.setattr(tasks, "run_runtime_task", jobs.append)
        sent = self.app.queue.take()
        for item in sent:
            tasks.execute_run(*(str(arg) for arg in item.args))
        assert len(jobs) == len(sent), "execute_run 没有把运行交给 run_runtime_task"
        context = self.worker_context()
        for job in jobs:
            await job(context)
        return sent


def _of_run(requests: Iterable[ChatRequest], run_id: str) -> list[ChatRequest]:
    return [request for request in requests if request.attribution.run_id == run_id]


async def _get_ok(client: httpx.AsyncClient, path: str) -> httpx.Response:
    response = await client.get(path)
    assert response.status_code == HTTPStatus.OK, response.text
    return response


def build_acceptance_stack(
    factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AcceptanceStack:
    """用完要 await stack.app.aclose()。"""
    app = build_runtime_app(factory, settings=settings, engine=REAL_ENGINE)
    app.targets = install_fake_targets(monkeypatch)
    app.targets.add(CHAT_MODEL)
    model = PacedModelHub(chat_handler=replying(DEFAULT_REPLY))
    model.add_space(SPACE_ID, dims=DIMS, model_id=f"embed-{SPACE_ID}")

    def model_hub_service(deps: ModelHubDeps, session: AsyncSession) -> PacedModelHub:
        return model

    monkeypatch.setattr(runtime_deps, "build_model_hub_service", model_hub_service)
    # 同一个 FakeAsyncRedis 上换成 WatchedEventStream：api、事件流接口、worker 都经它读写
    events = WatchedEventStream(app.redis)
    app.events = events
    app.app.state.redis.run_events = events
    hub_deps = ModelHubDeps(cipher=CIPHER, session_factory=factory)
    deps = build_engine_deps(
        settings=settings,
        factory=factory,
        events=events,
        model_hub=hub_deps,
        # 验收用的图不带工具节点、HTTP 请求节点，智能体节点也不绑工具：一次也不调 toolhub
        toolhub=UnusedToolhub(),
        resources=app.app.state.iam_resources,
    )
    runtime = ApiRuntime(deps, engine=REAL_ENGINE, tasks=app.tasks, queue=app.queue)
    app.app.state.runtime = runtime
    app.runtime = runtime
    return AcceptanceStack(
        app=app, events=events, model=model, model_hub_deps=hub_deps, monkeypatch=monkeypatch
    )
