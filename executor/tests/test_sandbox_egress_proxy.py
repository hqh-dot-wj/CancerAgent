"""出网的执行接上真的沙箱出口代理（6.2、6.3）：两头各自测过，这里验证它们能接起来。

链路：沙箱里的用户代码 → 运行器的转发（127.0.0.1:3128）→ /run/egress.sock → 出口代理 → 测试上游。
- executor 用真的 SocketEgress，经 control.sock 登记、撤销授权；
- 代理在测试进程里起，注入解析器、地址策略和连接器（tests/egress_proxy/support.py）：
  测试域名解析成文档地址，只有这个地址算公网，连接器把它接到本机的回显服务。
  不碰真实网络，也不连外部主机；
- 用户代码只访问 .test 结尾的保留域名，自己按 HTTPS_PROXY 里的令牌发 CONNECT。回显服务不是
  HTTPS，所以不握 TLS，直接收发字节；
- 函数工具和技能脚本（store-v1.md 8.2）各跑一遍，出网的规则是同一套。

socket 所在目录的两个环境变量同 test_sandbox_egress.py。默认不跑：-m sandbox。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import pytest

from app.config import ExecutorSettings
from app.egress_client import EgressGrant, SocketEgress
from app.egress_proxy.config import ProxyConfig
from app.egress_proxy.logs import AUTH_FAILED, DENIED_DOMAIN, OK
from app.egress_proxy.policy import AddressPolicy
from app.egress_proxy.proxy import SandboxProxy
from app.egress_proxy.registry import Registry
from app.egress_proxy.server import EgressProxy
from app.generated.executor.v1 import executor_pb2
from app.sandbox.docker import DockerDriver
from app.sandbox.driver import managed_labels
from app.service import ExecutorService
from tests.egress_proxy.support import Echo, FakeDns, FakeNet, LogWatch, is_test_public
from tests.package_support import script_fields, skill_package
from tests.sandbox_support import execute

pytestmark = [pytest.mark.sandbox, pytest.mark.linux]

TEST_LABEL = "agentplatform.test=m32"
OUR_CONTAINERS = managed_labels({"agentplatform.test": "m32"})
EGRESS_DIR_ENV = "EXECUTOR_TEST_EGRESS_DIR"
EGRESS_HOST_DIR_ENV = "EXECUTOR_TEST_EGRESS_HOST_DIR"
PROXY_LOGGER = "app.egress_proxy"
DOMAIN = "api.example.test"
PAYLOAD = "ping-through-the-proxy"
TIMEOUT_MS = 30_000
KILL_GRACE_S = 0.5

CONNECT_PROBE = r"""
import base64
import os
import socket
from urllib.parse import urlsplit

PAYLOAD = b"ping-through-the-proxy"


def tunnel(host, credentials):
    conn = socket.create_connection(("127.0.0.1", 3128), timeout=10)
    head = (
        f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n"
        f"Proxy-Authorization: Basic {credentials}\r\n\r\n"
    )
    conn.sendall(head.encode())
    reply = b""
    while b"\r\n\r\n" not in reply:
        chunk = conn.recv(4096)
        if not chunk:
            break
        reply += chunk
    status = int(reply.split(b" ", 2)[1]) if reply else 0
    return conn, status


def echo(conn):
    conn.sendall(PAYLOAD)
    received = b""
    while len(received) < len(PAYLOAD):
        chunk = conn.recv(4096)
        if not chunk:
            break
        received += chunk
    return received.decode()


def main():
    proxy = urlsplit(os.environ["HTTPS_PROXY"])
    ours = base64.b64encode(f"{proxy.username}:{proxy.password}".encode()).decode()
    conn, allowed = tunnel("api.example.test", ours)
    echoed = echo(conn) if allowed == 200 else ""
    conn.close()
    other, undeclared = tunnel("other.example.test", ours)
    other.close()
    wrong = base64.b64encode(b"exec:not-the-token-of-this-run").decode()
    bad, bad_token = tunnel("api.example.test", wrong)
    bad.close()
    return {
        "allowed": allowed,
        "echo": echoed,
        "undeclared": undeclared,
        "bad_token": bad_token,
    }
"""
SCRIPT_PROBE = f"{CONNECT_PROBE}\n\nimport json\n\nprint(json.dumps(main()))\n"
EXPECTED = {"allowed": 200, "echo": PAYLOAD, "undeclared": 403, "bad_token": 407}
LIMITS = executor_pb2.ExecutionLimits(timeout_ms=TIMEOUT_MS, memory_mb=256)


class RecordingEgress(SocketEgress):
    """真的控制客户端，另外记下登记过的授权，测试用来拿这次的令牌。"""

    def __init__(self, control_socket: str) -> None:
        super().__init__(control_socket)
        self.grants: list[EgressGrant] = []

    async def register(self, grant: EgressGrant) -> None:
        self.grants.append(grant)
        await super().register(grant)


@dataclass
class Paths:
    sandbox: str  # 测试进程里的路径，代理在这里建 socket
    control: str
    sandbox_on_host: str  # Docker 守护进程看到的同一个文件，挂进沙箱


@pytest.fixture
def paths() -> Iterator[Paths]:
    local_dir = os.environ.get(EGRESS_DIR_ENV, "")
    with contextlib.ExitStack() as stack:
        if not local_dir:
            local_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="m32-"))
        host_dir = os.environ.get(EGRESS_HOST_DIR_ENV) or local_dir
        suffix = uuid.uuid4().hex[:8]
        yield Paths(
            sandbox=f"{local_dir}/sandbox-{suffix}.sock",
            control=f"{local_dir}/control-{suffix}.sock",
            sandbox_on_host=f"{host_dir}/sandbox-{suffix}.sock",
        )


@pytest.fixture
def logs() -> Iterator[LogWatch]:
    """收下代理每条隧道的日志。"""
    watch = LogWatch()
    logger = logging.getLogger(PROXY_LOGGER)
    level = logger.level
    logger.addHandler(watch)
    logger.setLevel(logging.DEBUG)
    yield watch
    logger.removeHandler(watch)
    logger.setLevel(level)


@contextlib.asynccontextmanager
async def _proxy(paths: Paths) -> AsyncIterator[tuple[Registry, Echo]]:
    echo = Echo()
    await echo.start()
    registry = Registry()
    sandbox = SandboxProxy(
        registry,
        policy=AddressPolicy(is_public=is_test_public),
        resolver=FakeDns(),
        connector=FakeNet(echo.port),
    )
    config = ProxyConfig(sandbox_socket=paths.sandbox, control_socket=paths.control)
    proxy = EgressProxy(config, registry=registry, sandbox=sandbox)
    await proxy.start()
    try:
        yield registry, echo
    finally:
        await proxy.stop()
        await echo.stop()


async def _remove_ours(driver: DockerDriver) -> None:
    for item in await driver.list(OUR_CONTAINERS):
        await driver.remove(item.id)


@contextlib.asynccontextmanager
async def _service(
    image: str, paths: Paths
) -> AsyncIterator[tuple[ExecutorService, RecordingEgress]]:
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
        egress_sandbox_socket=paths.sandbox_on_host,
        egress_control_socket=paths.control,
    )
    egress = RecordingEgress(paths.control)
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


def _check_tunnels(
    egress: RecordingEgress, logs: LogWatch, response: executor_pb2.ExecuteResponse
) -> None:
    """代理放行一条、拒绝两条；令牌不在日志里，也不在响应里。"""
    # 隧道结束时才记日志：放行的那条要等两头都关掉，可能排在后面
    results = sorted(item["result"] for item in logs.tunnels())
    assert results == sorted([OK, DENIED_DOMAIN, AUTH_FAILED])
    (grant,) = egress.grants
    assert grant.domains == (DOMAIN,)
    assert grant.token not in logs.formatted()
    assert grant.token.encode() not in response.SerializeToString()


async def test_a_declared_domain_tunnels_through_the_real_proxy(
    runtime_image: str, paths: Paths, logs: LogWatch
) -> None:
    async with (
        _proxy(paths) as (registry, echo),
        _service(runtime_image, paths) as (service, egress),
    ):
        assert egress.available
        response = await execute(
            service,
            kind=executor_pb2.EXECUTION_KIND_FUNCTION,
            source=CONNECT_PROBE,
            allowed_domains=[DOMAIN],
            limits=LIMITS,
        )
        assert registry.grant_count == 0  # 执行结束就撤销了
        assert await echo.finished(1) == [len(PAYLOAD)]
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED, response
    assert json.loads(response.output_json) == EXPECTED
    _check_tunnels(egress, logs, response)


async def test_a_script_reaches_only_its_declared_domains(
    runtime_image: str, paths: Paths, logs: LogWatch
) -> None:
    package = skill_package({"run.py": SCRIPT_PROBE})
    async with (
        _proxy(paths) as (registry, echo),
        _service(runtime_image, paths) as (service, egress),
    ):
        response = await execute(
            service, **script_fields(package, allowed_domains=[DOMAIN], limits=LIMITS)
        )
        assert registry.grant_count == 0
        assert await echo.finished(1) == [len(PAYLOAD)]
    assert response.status == executor_pb2.EXECUTION_STATUS_SUCCEEDED, response
    assert response.exit_code == 0, response.stderr.text
    assert json.loads(response.stdout.text) == EXPECTED
    _check_tunnels(egress, logs, response)
