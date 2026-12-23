"""出网的执行在真 Docker 上（6.1、第 7 节）：代理变量、运行器里的转发、返回前的脱敏。

这些测试验证的是我们自己的沙箱和转发：测试自己起一个 Unix socket 服务当出口代理，收到 CONNECT
就记下请求行和 Proxy-Authorization，回 200，然后原样回显（TLS 握不成，用户代码自己接住）。
用户代码只访问 .test 结尾的保留域名，不连任何外部主机；密钥是一眼能看出的测试值。
出网授权用内存里的假客户端，不连真的控制 socket。

沙箱容器挂的是 Docker 守护进程那边的路径。测试进程和守护进程看到的路径不同时（比如 Windows 上
测试跑在 Linux 容器里），用两个环境变量给出同一个目录：
- EXECUTOR_TEST_EGRESS_DIR：测试进程里的目录，假代理的 socket 建在这里；
- EXECUTOR_TEST_EGRESS_HOST_DIR：守护进程看到的同一个目录，不给就和上面相同。
都不给时用一个临时目录（Linux 上测试和守护进程在同一台机器）。默认不跑：-m sandbox。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import socket
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field

import pytest

from app.config import ExecutorSettings
from app.egress_client import EgressGrant
from app.generated.executor.v1 import executor_pb2
from app.redact import MARKER
from app.sandbox.docker import DockerDriver
from app.sandbox.driver import managed_labels
from app.sandbox.spec import SANDBOX_UID
from app.service import ExecutorService
from tests.redaction_support import SECRET
from tests.sandbox_support import execute

pytestmark = [pytest.mark.sandbox, pytest.mark.linux]

TEST_LABEL = "agentplatform.test=x4"
OUR_CONTAINERS = managed_labels({"agentplatform.test": "x4"})
EGRESS_DIR_ENV = "EXECUTOR_TEST_EGRESS_DIR"
EGRESS_HOST_DIR_ENV = "EXECUTOR_TEST_EGRESS_HOST_DIR"
DOMAIN = "api.example.test"
HEAD_END = b"\r\n\r\n"
ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"
TIMEOUT_MS = 30_000
KILL_GRACE_S = 0.5

NO_PROXY_PROBE = """
import os
import socket


def main():
    names = sorted(name for name in os.environ if name.lower().endswith("_proxy"))
    try:
        socket.create_connection(("127.0.0.1", 3128), timeout=2).close()
        connect = "connected"
    except OSError as exc:
        connect = type(exc).__name__
    return {"names": names, "connect": connect, "socket": os.path.exists("/run/egress.sock")}
"""

CLIENTS_PROBE = """
import httpx
import requests

URL = "https://api.example.test/v1/ping"


def main():
    results = {}
    calls = {
        "httpx": lambda: httpx.get(URL, timeout=10),
        "requests": lambda: requests.get(URL, timeout=10),
    }
    for name, call in calls.items():
        try:
            call()
            results[name] = "ok"
        except Exception as exc:
            results[name] = type(exc).__name__
    return results
"""

LEAK_PROBE = """
import os
import sys


def main():
    print(os.environ["API_KEY"])
    print(os.environ["HTTPS_PROXY"])
    sys.stderr.write(os.environ["https_proxy"])
    return {"key": os.environ["API_KEY"], os.environ["API_KEY"]: 1}
"""


@dataclass
class MemoryEgress:
    """出网授权的假客户端：总是可用，记下登记和撤销。"""

    grants: list[EgressGrant] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return True

    @property
    def generation(self) -> int:
        return 0

    async def ping(self) -> bool:
        return True

    async def register(self, grant: EgressGrant) -> None:
        self.grants.append(grant)

    async def revoke(self, execution_id: str) -> None:
        self.revoked.append(execution_id)


@dataclass
class TunnelProxy:
    """假的出口代理：记下每个隧道的请求头，回 200，之后原样回显。"""

    heads: list[list[str]] = field(default_factory=list)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(HEAD_END)
            self.heads.append(head.decode("latin-1").split("\r\n")[:-2])
            writer.write(ESTABLISHED)
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            pass
        finally:
            writer.close()


def _headers(head: list[str]) -> dict[str, str]:
    pairs = (line.split(":", 1) for line in head[1:] if ":" in line)
    return {name.strip().lower(): value.strip() for name, value in pairs}


@pytest.fixture
def proxy_socket() -> Iterator[tuple[socket.socket, str]]:
    """假代理监听的 socket，以及 Docker 守护进程看到的同一个路径。

    沙箱里连 socket 的是 65534：把 socket 交给它（要 root），不放宽权限。
    socket 是按文件挂进沙箱的，宿主上父目录的权限不影响沙箱里的连接。
    """
    local_dir = os.environ.get(EGRESS_DIR_ENV, "")
    with contextlib.ExitStack() as stack:
        if not local_dir:
            local_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="x4-"))
        host_dir = os.environ.get(EGRESS_HOST_DIR_ENV) or local_dir
        path = f"{local_dir}/sandbox-{uuid.uuid4().hex[:8]}.sock"
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stack.callback(listener.close)
        listener.bind(path)
        stack.callback(_unlink, path)
        try:
            os.chown(path, SANDBOX_UID, SANDBOX_UID)
        except PermissionError:
            pytest.skip("要 root 才能把假代理的 socket 交给沙箱用户 65534")
        listener.listen()
        yield listener, f"{host_dir}/{os.path.basename(path)}"


def _unlink(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)


@contextlib.asynccontextmanager
async def _proxy(listener: socket.socket) -> AsyncIterator[TunnelProxy]:
    proxy = TunnelProxy()
    server = await asyncio.start_unix_server(proxy.handle, sock=listener, cleanup_socket=False)
    try:
        yield proxy
    finally:
        server.close()


async def _remove_ours(driver: DockerDriver) -> None:
    for item in await driver.list(OUR_CONTAINERS):
        await driver.remove(item.id)


@contextlib.asynccontextmanager
async def _service(
    image: str, socket_path: str
) -> AsyncIterator[tuple[ExecutorService, MemoryEgress]]:
    settings = ExecutorSettings(
        _env_file=None,
        app_env="dev",
        sandbox_driver="docker",
        sandbox_runtime="runc",
        runtime_image=image,
        require_mtls=False,
        extra_labels=(TEST_LABEL,),
        warm_pool_size=0,
        memory_tiers_mb=(256,),
        workspace_mb=16,
        egress_sandbox_socket=socket_path,
    )
    egress = MemoryEgress()
    service = ExecutorService(settings, DockerDriver(), egress=egress, kill_grace_s=KILL_GRACE_S)
    try:
        await service.start()
        assert service.ready, service.problems
        yield service, egress
    finally:
        await service.close()
        cleanup = DockerDriver()
        try:
            await _remove_ours(cleanup)
        finally:
            await cleanup.close()


def _egress_request(source: str) -> dict[str, object]:
    return {
        "kind": executor_pb2.EXECUTION_KIND_FUNCTION,
        "source": source,
        "allowed_domains": [DOMAIN],
        "secrets": {"API_KEY": SECRET},
        "limits": executor_pb2.ExecutionLimits(timeout_ms=TIMEOUT_MS, memory_mb=256),
    }


async def test_without_domains_there_are_no_proxy_variables_and_nothing_listens(
    runtime_image: str, proxy_socket: tuple[socket.socket, str]
) -> None:
    listener, socket_path = proxy_socket
    async with _proxy(listener) as proxy, _service(runtime_image, socket_path) as (service, egress):
        response = await execute(
            service,
            source=NO_PROXY_PROBE,
            limits=executor_pb2.ExecutionLimits(timeout_ms=TIMEOUT_MS, memory_mb=256),
        )
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED, response
    output = json.loads(response.output_json)
    assert output == {"names": [], "connect": "ConnectionRefusedError", "socket": False}
    assert egress.grants == []
    assert proxy.heads == []


async def test_httpx_and_requests_tunnel_through_the_forwarder_with_the_token(
    runtime_image: str, proxy_socket: tuple[socket.socket, str]
) -> None:
    listener, socket_path = proxy_socket
    async with _proxy(listener) as proxy, _service(runtime_image, socket_path) as (service, egress):
        response = await execute(service, **_egress_request(CLIENTS_PROBE))
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED, response
    output = json.loads(response.output_json)
    assert set(output) == {"httpx", "requests"}
    assert "ok" not in output.values()  # 假代理只回显，TLS 握不成
    token = egress.grants[0].token
    assert egress.revoked == [egress.grants[0].execution_id]
    credentials = "Basic " + base64.b64encode(f"exec:{token}".encode()).decode()
    assert len(proxy.heads) == len(output)
    for head in proxy.heads:
        assert head[0] == f"CONNECT {DOMAIN}:443 HTTP/1.1"
        assert _headers(head)["proxy-authorization"] == credentials


async def test_secret_and_token_printed_by_user_code_come_back_redacted(
    runtime_image: str, proxy_socket: tuple[socket.socket, str]
) -> None:
    listener, socket_path = proxy_socket
    async with _proxy(listener), _service(runtime_image, socket_path) as (service, egress):
        response = await execute(service, **_egress_request(LEAK_PROBE))
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED, response
    token = egress.grants[0].token
    assert response.stdout.text == f"{MARKER}\nhttp://exec:{MARKER}@127.0.0.1:3128\n"
    assert response.stderr.text == f"http://exec:{MARKER}@127.0.0.1:3128"
    assert json.loads(response.output_json) == {"key": MARKER, MARKER: 1}
    serialized = response.SerializeToString()
    assert SECRET.encode() not in serialized
    assert token.encode() not in serialized
