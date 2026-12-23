"""单元测试用的假驱动：在内存里模拟容器、attach、运行器的输出和退出。

- 每个容器收到一行请求（带包的还要收齐后面的块）后，按 behavior 决定写什么到 stdout、怎么退出；
- hang 的容器一直不退出，直到被 kill（退出码 137）；
- 记下每个容器的创建参数、收到的那一行请求和后面的块，测试据此检查密钥不进创建参数；
- fail 里放「操作名 → 异常」，那个操作就一直失败，测试据此模拟 Docker 出错；
  break_after 是收到多少字节以后连接断开，模拟运行器在收包的中途退出；
- image_files 是镜像里的文件，默认有一份运行环境清单；
- until 等到条件成立：容器每次变化（创建、启动、收到请求、退出、删除）时重查，不轮询。
EXECUTOR_SANDBOX_DRIVER=fake 时也用它：默认的 behavior 回一个成功的空结果。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from app.runtimes import RUNTIME_FILE
from app.sandbox.driver import (
    AttachedStream,
    ContainerState,
    ContainerSummary,
    DriverError,
    EngineInfo,
    JsonObject,
    NotFound,
    RuntimeInfo,
)
from runner.protocol import KIND_ANALYZE, KIND_SCRIPT, PROTOCOL_VERSION, ChangeInfo

SIGKILL_EXIT = 137
UNTIL_TIMEOUT_S = 5.0
HTTP_NOT_FOUND = 404
HTTP_CONFLICT = 409
LINE_END = b"\n"
DEFAULT_RUNTIMES = {
    "runc": RuntimeInfo(path="runc"),
    "runsc": RuntimeInfo(
        path="/usr/local/bin/runsc", args=("--platform=systrap", "--network=none")
    ),
    "runsc-egress": RuntimeInfo(
        path="/usr/local/bin/runsc",
        args=("--platform=systrap", "--network=none", "--host-uds=open"),
    ),
}
DEFAULT_RUNTIME = {
    "name": "python-3.13",
    "python_version": "3.13.0",
    "distributions": [{"name": "httpx", "version": "0.28.1"}],
}


@dataclass(slots=True)
class FakeRun:
    """一次执行在假容器里的表现。"""

    stdout: bytes = b""
    exit_code: int = 0
    oom_killed: bool = False
    hang: bool = False  # 一直不退出，直到被 kill
    delay_s: float = 0.0  # 输出之前等一会儿


Behavior = Callable[[dict[str, object]], FakeRun]


def _stream(text: str = "") -> dict[str, object]:
    return {"text": text, "truncated": False, "total_bytes": len(text.encode("utf-8"))}


def success_frame(
    output: dict[str, object] | None, *, stdout: str = "", analysis: object = None
) -> bytes:
    frame = {
        "v": PROTOCOL_VERSION,
        "status": "succeeded",
        "output": output,
        "error": None,
        "stdout": _stream(stdout),
        "stderr": _stream(),
        "analysis": analysis,
    }
    return json.dumps(frame).encode("utf-8")


def failure_frame(code: str, message: str = "", *, error_type: str = "") -> bytes:
    error = {"code": code, "type": error_type, "message": message, "traceback": ""}
    frame = {
        "v": PROTOCOL_VERSION,
        "status": "failed",
        "output": None,
        "error": error,
        "stdout": _stream(),
        "stderr": _stream(),
        "analysis": None,
    }
    return json.dumps(frame).encode("utf-8")


def script_reply(
    *,
    exit_code: int = 0,
    stdout: str = "",
    changes: Sequence[ChangeInfo] = (),
    snapshot: bytes = b"",
) -> bytes:
    """脚本的结果帧，后面跟着新的快照。"""
    frame = json.loads(success_frame(None, stdout=stdout))
    extra = {
        "exit_code": exit_code,
        "changes": list(changes),
        "blocks": {"workspace": len(snapshot)},
    }
    return json.dumps({**frame, **extra}).encode("utf-8") + LINE_END + snapshot


EMPTY_ANALYSIS = {
    "found": False,
    "is_async": False,
    "parameters": [],
    "takes_ctx": False,
    "has_var_args": False,
    "has_positional_only": False,
    "summary": "",
}


def default_behavior(request: dict[str, object]) -> FakeRun:
    if request.get("kind") == KIND_ANALYZE:
        return FakeRun(stdout=success_frame(None, analysis=EMPTY_ANALYSIS))
    if request.get("kind") == KIND_SCRIPT:
        return FakeRun(stdout=script_reply())
    return FakeRun(stdout=success_frame({}))


@dataclass(slots=True, eq=False)
class FakeContainer:
    id: str
    config: JsonObject
    labels: dict[str, str]
    created_at: float
    state: str = "created"
    exit_code: int = 0
    oom_killed: bool = False
    received: bytes = b""
    exited: asyncio.Event = field(default_factory=asyncio.Event)
    output: asyncio.Queue[bytes | None] = field(default_factory=asyncio.Queue)


def _complete_request(received: bytearray) -> tuple[bytes, bytes] | None:
    """收齐了就拆成（那一行，后面的块），没收齐返回 None。"""
    line, newline, rest = bytes(received).partition(LINE_END)
    if not newline:
        return None
    sizes = json.loads(line).get("blocks") or {}
    return (line + newline, rest) if len(rest) >= sum(sizes.values()) else None


class FakeStream:
    def __init__(self, driver: FakeDriver, container: FakeContainer) -> None:
        self._driver = driver
        self._container = container
        self._buffer = bytearray()

    async def write(self, data: bytes) -> None:
        self._driver.check("write")
        if self._container.state != "running":
            raise DriverError("write", "容器已经退出")
        self._buffer += data
        limit = self._driver.break_after
        if limit is not None and len(self._buffer) > limit:
            raise DriverError("write", "连接已经断开")
        request = None if self._container.received else _complete_request(self._buffer)
        if request is not None:
            self._driver.deliver(self._container, *request)

    async def read(self) -> bytes | None:
        item = await self._container.output.get()
        if item is None:
            self._container.output.put_nowait(None)  # 之后再读也是 EOF
        return item


class FakeDriver:
    """在内存里的 Docker。"""

    def __init__(
        self,
        *,
        behavior: Behavior = default_behavior,
        runtimes: Mapping[str, RuntimeInfo] | None = None,
        missing_images: Sequence[str] = (),
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.behavior = behavior
        self.engine = EngineInfo(server_version="fake", runtimes=dict(runtimes or DEFAULT_RUNTIMES))
        self.missing_images = set(missing_images)
        self.image_ids: dict[str, str] = {}  # 测试里换掉某个标签对应的镜像 ID，模拟重建了镜像
        self.containers: dict[str, FakeContainer] = {}
        self.created: list[JsonObject] = []
        self.requests: list[bytes] = []
        self.blocks: list[bytes] = []  # 每次请求那一行后面的字节，没有就是空的
        self.break_after: int | None = None
        self.image_files = {RUNTIME_FILE: json.dumps(DEFAULT_RUNTIME).encode("utf-8")}
        self.pulled: list[str] = []
        self.calls: Counter[str] = Counter()
        self.fail: dict[str, DriverError] = {}
        self._wall = wall
        self._tasks: set[asyncio.Task[None]] = set()
        self._serial = 0
        self._change = asyncio.Event()

    # ------------------------------------------------------------ 测试辅助

    def check(self, operation: str) -> None:
        self.calls[operation] += 1
        error = self.fail.get(operation)
        if error is not None:
            raise error

    def changed(self) -> None:
        """容器有变化：叫醒 until 里等着的。"""
        self._change.set()
        self._change = asyncio.Event()

    async def until(
        self, condition: Callable[[], bool], *, timeout_s: float = UNTIL_TIMEOUT_S
    ) -> None:
        """等到 condition 成立；超时抛 TimeoutError。"""
        async with asyncio.timeout(timeout_s):
            while not condition():
                await self._change.wait()

    def running(self) -> list[FakeContainer]:
        return [item for item in self.containers.values() if item.state == "running"]

    def exit_container(self, container_id: str, exit_code: int = 0) -> None:
        """模拟运行器自己退出（比如空等 10 分钟）。"""
        self._finish(self.containers[container_id], exit_code)

    def deliver(self, container: FakeContainer, line: bytes, blocks: bytes = b"") -> None:
        container.received = line
        self.requests.append(line)
        self.blocks.append(blocks)
        self.changed()
        run = self.behavior(json.loads(line))
        task = asyncio.create_task(self._play(container, run))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _play(self, container: FakeContainer, run: FakeRun) -> None:
        if run.delay_s:
            await asyncio.sleep(run.delay_s)
        if container.state != "running":
            return
        if run.stdout:
            container.output.put_nowait(run.stdout)
        if run.hang:
            return
        self._finish(container, run.exit_code, oom_killed=run.oom_killed)

    def _finish(
        self, container: FakeContainer, exit_code: int, *, oom_killed: bool = False
    ) -> None:
        if container.state == "exited":
            return
        container.state = "exited"
        container.exit_code = exit_code
        container.oom_killed = oom_killed
        container.exited.set()
        container.output.put_nowait(None)
        self.changed()

    def _get(self, operation: str, container_id: str) -> FakeContainer:
        container = self.containers.get(container_id)
        if container is None:
            raise NotFound(operation, f"No such container: {container_id}", status=HTTP_NOT_FOUND)
        return container

    # ------------------------------------------------------------ SandboxDriver

    async def create(self, config: JsonObject) -> str:
        self.check("create")
        self._serial += 1
        container_id = hashlib.sha256(f"fake-{self._serial}".encode()).hexdigest()
        raw_labels = config.get("Labels")
        labels: dict[str, str] = {}
        if isinstance(raw_labels, Mapping):
            labels = {str(key): str(value) for key, value in raw_labels.items()}
        self.containers[container_id] = FakeContainer(
            id=container_id, config=config, labels=labels, created_at=self._wall()
        )
        self.created.append(config)
        self.changed()
        return container_id

    async def start(self, container_id: str) -> None:
        self.check("start")
        self._get("start", container_id).state = "running"
        self.changed()

    @asynccontextmanager
    async def attach(self, container_id: str) -> AsyncIterator[AttachedStream]:
        self.check("attach")
        container = self._get("attach", container_id)
        if container.state != "running":
            raise DriverError(
                "attach", "You cannot attach to a stopped container", status=HTTP_CONFLICT
            )
        yield FakeStream(self, container)

    async def wait(self, container_id: str, timeout_s: float) -> int:
        self.check("wait")
        container = self._get("wait", container_id)
        try:
            async with asyncio.timeout(timeout_s):
                await container.exited.wait()
        except TimeoutError as exc:
            raise DriverError("wait", "超时") from exc
        return container.exit_code

    async def kill(self, container_id: str) -> None:
        self.check("kill")
        container = self.containers.get(container_id)
        if container is not None and container.state == "running":
            self._finish(container, SIGKILL_EXIT)

    async def remove(self, container_id: str) -> None:
        self.check("remove")
        container = self.containers.pop(container_id, None)
        if container is not None:
            self._finish(container, SIGKILL_EXIT)
        self.changed()

    async def list(self, labels: Mapping[str, str]) -> Sequence[ContainerSummary]:
        self.check("list")
        wanted = set(labels.items())
        return [
            ContainerSummary(
                id=item.id, labels=item.labels, state=item.state, created_at=item.created_at
            )
            for item in self.containers.values()
            if wanted <= set(item.labels.items())
        ]

    async def inspect(self, container_id: str) -> ContainerState:
        self.check("inspect")
        container = self._get("inspect", container_id)
        return ContainerState(
            running=container.state == "running",
            exit_code=container.exit_code,
            oom_killed=container.oom_killed,
        )

    async def info(self) -> EngineInfo:
        self.check("info")
        return self.engine

    async def image_id(self, image: str) -> str | None:
        self.check("image")
        if not image or image in self.missing_images:
            return None
        return self.image_ids.get(image) or "sha256:" + hashlib.sha256(image.encode()).hexdigest()

    async def pull(self, image: str) -> None:
        self.check("pull")
        self.pulled.append(image)
        self.missing_images.discard(image)

    async def read_image_file(self, image: str, path: str, labels: Mapping[str, str]) -> bytes:
        self.check("read_image_file")
        content = self.image_files.get(path)
        if content is None:
            raise NotFound("archive", f"Could not find the file {path}", status=HTTP_NOT_FOUND)
        return content

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
