"""平台连 executor 的客户端（docs/design/executor-v1.md 8.1、8.2，store-v1.md 8.1、8.3；
app/toolhub/executor/client.py）。

- 发 protobuf 到 POST /v1/executions；读超时是执行上限加 5 秒，建连超时按设置；
- GET /v1/runtimes 取运行环境；带包的请求分块写，请求体、响应的上限按带没带包、执行种类分；
- 没拿到 ExecuteResponse 的都换成 ExecutorFailure：建连阶段的可重试，请求发出去以后的不可重试；
- 被取消时连接随之关掉（真的起一个 TCP 服务看对方断开）；不读代理环境变量；
- https 时校验服务端证书、带客户端证书（真的起一个要求客户端证书的 TLS 服务）。
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import ssl
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.core.config import Settings
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_CODE,
    EXECUTION_KIND_FUNCTION,
    EXECUTION_KIND_SCRIPT,
    EXECUTION_STATUS_FAILED,
    EXECUTION_STATUS_SUCCEEDED,
    ISOLATION_SANDBOX,
    Distribution,
    ExecuteRequest,
    ExecuteResponse,
    ExecutionLimits,
    ListRuntimesResponse,
    Runtime,
    StreamPreview,
)
from app.toolhub.executor.client import (
    EXECUTIONS_PATH,
    PACKAGE_GRACE_SECONDS,
    PACKAGE_REQUEST_MAX_BYTES,
    READ_GRACE_SECONDS,
    REQUEST_MAX_BYTES,
    RESPONSE_MAX_BYTES,
    RUNTIMES_PATH,
    SCRIPT_RESPONSE_MAX_BYTES,
    ExecutorClient,
    over_request_limit,
)
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure

pytestmark = pytest.mark.unit

BASE = "http://executor.test:8001"
WAIT_SECONDS = 5
MIB = 1024 * 1024
EXECUTOR_APP = Path(__file__).resolve().parents[4] / "executor" / "app"


def _settings(settings: Settings, **update: Any) -> Settings:
    return settings.model_copy(update={"executor_base_url": BASE, **update})


def _request(timeout_ms: int = 5000) -> ExecuteRequest:
    return ExecuteRequest(
        request_id="idem-key-0123456789",
        run_id="run_1",
        kind=EXECUTION_KIND_CODE,
        isolation=ISOLATION_SANDBOX,
        source='def main(x):\n    return {"y": x}\n',
        entry="main",
        arguments_json=b'{"x": 1}',
        limits=ExecutionLimits(timeout_ms=timeout_ms, memory_mb=256),
    )


REPLY = ExecuteResponse(
    status=EXECUTION_STATUS_SUCCEEDED,
    output_json=b'{"y": 1}',
    stdout=StreamPreview(text="hi\n", truncated=False, total_bytes=3),
    duration_ms=42,
)


def _proto(reply: ExecuteResponse, status_code: int = 200) -> httpx.Response:
    headers = {"content-type": "application/protobuf"}
    return httpx.Response(status_code, content=reply.SerializeToString(), headers=headers)


def _client(
    settings: Settings, handler: Callable[[httpx.Request], httpx.Response], **update: Any
) -> ExecutorClient:
    return ExecutorClient(_settings(settings, **update), transport=httpx.MockTransport(handler))


def _failure(result: object) -> ExecutorFailure:
    assert isinstance(result, ExecutorFailure)
    return result


# ---------------------------------------------------------------- 请求与响应


@pytest.mark.parametrize(
    ("base", "connect_ms", "timeout_ms", "expected"),
    [
        (BASE, 2000, 5000, {"connect": 2.0, "read": 10.0, "write": 2.0, "pool": 2.0}),
        (f"{BASE}/", 500, 300_000, {"connect": 0.5, "read": 305.0, "write": 0.5, "pool": 0.5}),
    ],
)
async def test_posts_protobuf_and_decodes_the_reply(
    test_settings: Settings,
    base: str,
    connect_ms: int,
    timeout_ms: int,
    expected: dict[str, float],
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _proto(REPLY)

    client = _client(
        test_settings, handler, executor_base_url=base, executor_connect_timeout_ms=connect_ms
    )
    reply = await client.execute(_request(timeout_ms))

    assert reply == REPLY
    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", f"{BASE}{EXECUTIONS_PATH}")
    assert request.headers["content-type"] == "application/protobuf"
    assert request.headers["accept"] == "application/protobuf"
    assert ExecuteRequest.FromString(request.content) == _request(timeout_ms)
    assert request.extensions["timeout"] == expected
    assert expected["read"] == timeout_ms / 1000 + READ_GRACE_SECONDS


async def test_packaged_requests_wait_for_unpacking(test_settings: Settings) -> None:
    """带包的多等一会儿：executor 解包、打工作区快照的时间算在用户代码的超时之外。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _proto(REPLY)

    request = _request(5000)
    request.package = b"zip"
    await _client(test_settings, handler).execute(request)
    expected = 5 + READ_GRACE_SECONDS + PACKAGE_GRACE_SECONDS
    assert seen[0].extensions["timeout"]["read"] == expected


def test_package_grace_matches_the_executor() -> None:
    """两边要一样：少等了，跑完的调用会报成超时；多等了，卡住的 executor 白占着运行。"""
    source = (EXECUTOR_APP / "execution.py").read_text(encoding="utf-8")
    found = re.search(r"^PAYLOAD_ALLOWANCE_S = ([\d.]+)$", source, re.MULTILINE)
    assert found is not None
    assert float(found.group(1)) == PACKAGE_GRACE_SECONDS


async def test_failed_executions_are_replies_too(test_settings: Settings) -> None:
    failed = ExecuteResponse(
        status=EXECUTION_STATUS_FAILED, error_code="CODE_ERROR", error_message="boom"
    )
    client = _client(test_settings, lambda _request: _proto(failed))
    assert await client.execute(_request()) == failed


@pytest.mark.parametrize(
    ("status_code", "code"),
    [
        (503, ExecutorCode.SANDBOX_ERROR),
        (408, ExecutorCode.SANDBOX_ERROR),  # 请求体没按时传完，和没写完一样：代码没开始跑
        (413, ExecutorCode.RESOURCE_LIMIT),
        (400, ExecutorCode.EXECUTOR_ERROR),
        (415, ExecutorCode.EXECUTOR_ERROR),
        (422, ExecutorCode.EXECUTOR_ERROR),
        (500, ExecutorCode.EXECUTOR_ERROR),
        (502, ExecutorCode.EXECUTOR_ERROR),
    ],
)
async def test_statuses_other_than_200_are_failures(
    test_settings: Settings, status_code: int, code: ExecutorCode
) -> None:
    client = _client(test_settings, lambda _request: _proto(REPLY, status_code))
    failure = _failure(await client.execute(_request()))
    assert failure.code is code
    assert failure.retryable is (code is ExecutorCode.SANDBOX_ERROR)
    assert "executor.test" not in failure.message


async def test_redirects_are_not_followed(test_settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(307, headers={"location": "http://169.254.169.254/"})

    failure = _failure(await _client(test_settings, handler).execute(_request()))
    assert failure.code is ExecutorCode.EXECUTOR_ERROR
    assert len(seen) == 1


@pytest.mark.parametrize(
    "content",
    [b"not protobuf", b"", ExecuteResponse(output_json=b"{}").SerializeToString()],
    ids=["garbage", "empty", "status-unspecified"],
)
async def test_replies_off_the_contract_are_failures(
    test_settings: Settings, content: bytes
) -> None:
    client = _client(test_settings, lambda _request: httpx.Response(200, content=content))
    failure = _failure(await client.execute(_request()))
    assert (failure.code, failure.retryable) == (ExecutorCode.EXECUTOR_ERROR, False)


async def test_replies_over_the_limit_are_failures(test_settings: Settings) -> None:
    oversize = b"\x00" * (RESPONSE_MAX_BYTES + 1)
    client = _client(test_settings, lambda _request: httpx.Response(200, content=oversize))
    failure = _failure(await client.execute(_request()))
    assert failure.code is ExecutorCode.EXECUTOR_ERROR


async def test_only_scripts_may_bring_back_a_workspace(test_settings: Settings) -> None:
    """脚本的响应多带一份工作区快照（压缩后最多 16 MiB），别的执行还是 4 MiB。"""
    reply = ExecuteResponse(status=EXECUTION_STATUS_SUCCEEDED, workspace=b"\x00" * (16 * MIB))
    client = _client(test_settings, lambda _request: _proto(reply))
    script, function = _request(), _request()
    script.kind, function.kind = EXECUTION_KIND_SCRIPT, EXECUTION_KIND_FUNCTION

    assert await client.execute(script) == reply
    assert _failure(await client.execute(function)).code is ExecutorCode.EXECUTOR_ERROR
    assert (RESPONSE_MAX_BYTES, SCRIPT_RESPONSE_MAX_BYTES) == (4 * MIB, 20 * MIB)


# ---------------------------------------------------------------- 请求体


def _filled(size: int, **blocks: int) -> ExecuteRequest:
    """编码后正好 size 字节的请求：带 blocks 里那么大的包、工作区，差多少用 source 补。"""
    request = ExecuteRequest(kind=EXECUTION_KIND_FUNCTION)
    for name, length in blocks.items():
        setattr(request, name, b"\x00" * length)
    request.source = "x" * (size - request.ByteSize() - 8)
    request.source += "x" * (size - request.ByteSize())
    assert request.ByteSize() == size
    return request


def test_the_request_limit_depends_on_the_package_and_the_workspace() -> None:
    assert not over_request_limit(_filled(REQUEST_MAX_BYTES))
    assert over_request_limit(_filled(REQUEST_MAX_BYTES + 1))
    # 包、工作区不算进 1 MiB，其余的部分照旧
    assert not over_request_limit(_filled(8 * MIB + 1000, package=8 * MIB))
    assert over_request_limit(_filled(9 * MIB + 1000, package=8 * MIB))
    # 带了就是合计 32 MiB
    assert not over_request_limit(_filled(32 * MIB, package=8 * MIB, workspace=24 * MIB - 1000))
    assert over_request_limit(_filled(32 * MIB + 1, package=8 * MIB, workspace=24 * MIB - 1000))
    assert (REQUEST_MAX_BYTES, PACKAGE_REQUEST_MAX_BYTES) == (MIB, 32 * MIB)


class ChunkTransport(httpx.AsyncBaseTransport):
    """记下请求体是分几块写出去的。"""

    def __init__(self) -> None:
        self.request: httpx.Request | None = None
        self.chunks: list[bytes] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.request = request
        assert isinstance(request.stream, httpx.AsyncByteStream)
        self.chunks = [chunk async for chunk in request.stream]
        return _proto(REPLY)


async def test_a_large_body_is_written_in_chunks(test_settings: Settings) -> None:
    """写超时按块算：整份写的话，几 MiB 的制品要在 EXECUTOR_CONNECT_TIMEOUT_MS 里写完。"""
    transport = ChunkTransport()
    client = ExecutorClient(_settings(test_settings), transport=transport)
    sent = _request()
    sent.package = b"\x01" * (3 * MIB)

    assert await client.execute(sent) == REPLY

    assert transport.request is not None
    assert transport.request.headers["content-length"] == str(sent.ByteSize())
    assert "transfer-encoding" not in transport.request.headers
    assert max(len(chunk) for chunk in transport.chunks) <= MIB
    assert ExecuteRequest.FromString(b"".join(transport.chunks)) == sent


# ---------------------------------------------------------------- 运行环境


RUNTIMES = ListRuntimesResponse(
    runtimes=[
        Runtime(
            name="python-3.13",
            python_version="3.13.1",
            distributions=[Distribution(name="httpx", version="0.28.1")],
        )
    ]
)


async def test_runtimes_are_read_with_a_short_timeout(test_settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=RUNTIMES.SerializeToString())

    assert await _client(test_settings, handler).list_runtimes() == RUNTIMES

    (request,) = seen
    assert (request.method, str(request.url)) == ("GET", f"{BASE}{RUNTIMES_PATH}")
    assert request.headers["accept"] == "application/protobuf"
    assert request.extensions["timeout"] == {"connect": 2.0, "read": 5.0, "write": 2.0, "pool": 2.0}


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404), ExecutorCode.EXECUTOR_ERROR),
        (httpx.Response(503), ExecutorCode.SANDBOX_ERROR),
        (httpx.Response(200, content=b"not protobuf"), ExecutorCode.EXECUTOR_ERROR),
        (httpx.Response(200, content=b"\x00" * (MIB + 1)), ExecutorCode.EXECUTOR_ERROR),
    ],
    ids=["not-found", "busy", "garbage", "too-large"],
)
async def test_unusable_runtimes_are_failures(
    test_settings: Settings, response: httpx.Response, code: ExecutorCode
) -> None:
    failure = _failure(await _client(test_settings, lambda _request: response).list_runtimes())

    assert failure.code is code
    assert "executor.test" not in failure.message


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError, ExecutorCode.SANDBOX_ERROR),
        (httpx.ConnectTimeout, ExecutorCode.SANDBOX_ERROR),
        (httpx.PoolTimeout, ExecutorCode.SANDBOX_ERROR),
        (httpx.WriteError, ExecutorCode.SANDBOX_ERROR),
        (httpx.WriteTimeout, ExecutorCode.SANDBOX_ERROR),
        (httpx.ReadTimeout, ExecutorCode.TIMEOUT),
        (httpx.ReadError, ExecutorCode.EXECUTOR_ERROR),
        (httpx.RemoteProtocolError, ExecutorCode.EXECUTOR_ERROR),
        (httpx.UnsupportedProtocol, ExecutorCode.EXECUTOR_ERROR),
    ],
)
async def test_transport_errors_are_failures(
    test_settings: Settings, error: type[httpx.TransportError], code: ExecutorCode
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error("connect to executor.test:8001 failed", request=request)

    failure = _failure(await _client(test_settings, handler).execute(_request()))
    assert failure.code is code
    # 建连阶段的可重试：用户代码一定没跑
    assert failure.retryable is (code is ExecutorCode.SANDBOX_ERROR)
    assert "executor.test" not in failure.message


class ClosingTransport(httpx.MockTransport):
    def __init__(self) -> None:
        super().__init__(lambda _request: _proto(REPLY))
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


async def test_aclose_closes_the_client_once(test_settings: Settings) -> None:
    transport = ClosingTransport()
    client = ExecutorClient(_settings(test_settings), transport=transport)
    await client.aclose()
    assert transport.closed == 0

    assert await client.execute(_request()) == REPLY
    await client.aclose()
    await client.aclose()
    assert transport.closed == 1
    # 关掉以后再用会新建一个
    assert await client.execute(_request()) == REPLY
    await client.aclose()
    assert transport.closed == 2


# ---------------------------------------------------------------- 真的连一个服务


@dataclass
class FakeExecutor:
    """最小的 HTTP/1.1 服务：读一个请求；reply 为 None 时不回，等对方断开。"""

    reply: bytes | None = None
    bodies: list[bytes] = field(default_factory=list)
    peers: list[Any] = field(default_factory=list)
    got_request: asyncio.Event = field(default_factory=asyncio.Event)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await self._serve(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, ssl.SSLError):
            pass
        finally:
            self.disconnected.set()
            writer.close()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = re.search(rb"content-length:\s*(\d+)", head, re.IGNORECASE)
        assert length is not None
        self.bodies.append(await reader.readexactly(int(length.group(1))))
        self.peers.append(writer.get_extra_info("peercert"))
        self.got_request.set()
        if self.reply is None:
            await reader.read()  # 读到 EOF：平台关掉了连接
            return
        writer.write(
            b"HTTP/1.1 200 OK\r\ncontent-type: application/protobuf\r\n"
            + f"content-length: {len(self.reply)}\r\nconnection: close\r\n\r\n".encode()
            + self.reply
        )
        await writer.drain()


@contextlib.asynccontextmanager
async def serving(fake: FakeExecutor, tls: ssl.SSLContext | None = None) -> AsyncIterator[int]:
    server = await asyncio.start_server(fake.handle, "127.0.0.1", 0, ssl=tls)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        server.close_clients()
        async with asyncio.timeout(WAIT_SECONDS):
            await server.wait_closed()


async def test_cancelling_closes_the_connection(test_settings: Settings) -> None:
    """运行取消、整次运行超时都是取消任务：连接随之关掉，executor 看到断开就杀掉容器。"""
    fake = FakeExecutor()
    async with serving(fake) as port:
        client = ExecutorClient(
            _settings(test_settings, executor_base_url=f"http://127.0.0.1:{port}")
        )
        task = asyncio.create_task(client.execute(_request(timeout_ms=60_000)))
        async with asyncio.timeout(WAIT_SECONDS):
            await fake.got_request.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        async with asyncio.timeout(WAIT_SECONDS):
            await fake.disconnected.wait()
        await client.aclose()
    assert ExecuteRequest.FromString(fake.bodies[0]) == _request(timeout_ms=60_000)


async def test_proxy_environment_is_ignored(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    fake = FakeExecutor(reply=REPLY.SerializeToString())
    async with serving(fake) as port:
        client = ExecutorClient(
            _settings(test_settings, executor_base_url=f"http://127.0.0.1:{port}")
        )
        assert await client.execute(_request()) == REPLY
        await client.aclose()


# ---------------------------------------------------------------- mTLS


@dataclass(frozen=True)
class Pki:
    ca: Path
    server_cert: Path
    server_key: Path
    client_cert: Path
    client_key: Path


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> Path:
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def _write_cert(path: Path, cert: x509.Certificate) -> Path:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path


def _usage(*, ca: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=ca,
        crl_sign=ca,
        encipher_only=False,
        decipher_only=False,
    )


def _builder(
    subject: x509.Name, issuer: x509.Name, key: ec.EllipticCurvePrivateKey
) -> x509.CertificateBuilder:
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )


def _ca(directory: Path, name: str) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        _builder(_name(name), _name(name), key)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(_usage(ca=True), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert, _write_cert(directory / f"{name}.pem", cert)


def _leaf(
    directory: Path,
    name: str,
    issuer: tuple[ec.EllipticCurvePrivateKey, x509.Certificate],
    purpose: x509.ObjectIdentifier,
) -> tuple[Path, Path]:
    ca_key, ca_cert = issuer
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (
        _builder(_name(name), ca_cert.subject, key)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_usage(ca=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([purpose]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
    )
    if purpose == ExtendedKeyUsageOID.SERVER_AUTH:
        san = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
        builder = builder.add_extension(san, critical=False)
    cert = builder.sign(ca_key, hashes.SHA256())
    return _write_cert(directory / f"{name}.pem", cert), _write_key(directory / f"{name}.key", key)


def _pki(directory: Path) -> Pki:
    ca_key, ca_cert, ca_path = _ca(directory, "executor-ca")
    server = _leaf(directory, "executor", (ca_key, ca_cert), ExtendedKeyUsageOID.SERVER_AUTH)
    client = _leaf(directory, "platform", (ca_key, ca_cert), ExtendedKeyUsageOID.CLIENT_AUTH)
    return Pki(ca_path, *server, *client)


def _server_tls(pki: Pki) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(pki.ca))
    context.load_cert_chain(str(pki.server_cert), str(pki.server_key))
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _mtls_settings(settings: Settings, port: int, pki: Pki, ca: Path) -> Settings:
    return _settings(
        settings,
        executor_base_url=f"https://127.0.0.1:{port}",
        executor_ca_bundle=str(ca),
        executor_client_cert=str(pki.client_cert),
        executor_client_key=str(pki.client_key),
    )


async def test_https_verifies_the_server_and_presents_the_client_cert(
    test_settings: Settings, tmp_path: Path
) -> None:
    pki = _pki(tmp_path)
    fake = FakeExecutor(reply=REPLY.SerializeToString())
    async with serving(fake, _server_tls(pki)) as port:
        client = ExecutorClient(_mtls_settings(test_settings, port, pki, pki.ca))
        assert await client.execute(_request()) == REPLY
        await client.aclose()
    (peer,) = fake.peers
    assert peer["subject"] == ((("commonName", "platform"),),)


async def test_an_untrusted_server_cert_is_a_connect_failure(
    test_settings: Settings, tmp_path: Path
) -> None:
    pki = _pki(tmp_path)
    *_, other_ca = _ca(tmp_path, "someone-else")
    fake = FakeExecutor(reply=REPLY.SerializeToString())
    async with serving(fake, _server_tls(pki)) as port:
        client = ExecutorClient(_mtls_settings(test_settings, port, pki, other_ca))
        failure = _failure(await client.execute(_request()))
        await client.aclose()
    assert (failure.code, failure.retryable) == (ExecutorCode.SANDBOX_ERROR, True)
    assert fake.bodies == []
