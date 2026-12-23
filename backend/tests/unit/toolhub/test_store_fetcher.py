"""连仓库的 fetcher（docs/design/store-v1.md 6.1、6.2）：地址校验、钉 IP、代理、超时和限长。

域名都是 .test，解析结果由测试给；要真连的只连本机的服务器。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import httpx
import pytest
from tuf.api.exceptions import (
    DownloadError,
    DownloadHTTPError,
    DownloadLengthMismatchError,
    SlowRetrievalError,
)

from app.core.config import Settings
from app.toolhub.execution import egress
from app.toolhub.execution.egress import CheckedTarget, TargetChecker, TargetNotAllowedError
from app.toolhub.store_client import fetcher as fetcher_module
from app.toolhub.store_client.fetcher import (
    StoreAccess,
    StoreFetcher,
    check_access,
    open_fetcher,
    store_urls,
)
from tests.helpers.tuf_repo import TIMESTAMP_FILE, StoreServer, serve_store

pytestmark = pytest.mark.unit

METADATA_URL = "https://dl.store.test/metadata/"
TARGETS_URL = "https://files.store.test/targets/"
PRIVATE = {"toolhub_private_cidrs": "10.20.0.0/16"}
DIRECT = StoreAccess(proxy_url=None, ca_bundle=None, pinned=())


@pytest.fixture
def store() -> Iterator[StoreServer]:
    with serve_store() as server:
        yield server


# ---------------------------------------------------------------- 地址校验


def _resolve_to(monkeypatch: pytest.MonkeyPatch, *ips: str) -> None:
    async def resolver(_host: str, _port: int) -> Sequence[str]:
        return ips

    monkeypatch.setattr(egress, "check_target_url", TargetChecker(resolver=resolver).check)


async def test_direct_connections_pin_the_checked_addresses(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有代理时（只有开发环境）直连，两个地址都钉住校验过的 IP。"""
    _resolve_to(monkeypatch, "10.20.0.5", "10.20.0.6")
    settings = test_settings.model_copy(update=PRIVATE)
    access = await check_access(settings, METADATA_URL, TARGETS_URL)
    assert access.proxy_url is None
    assert [(item.host, item.resolved_ips) for item in access.pinned] == [
        ("dl.store.test", ("10.20.0.5", "10.20.0.6")),
        ("files.store.test", ("10.20.0.5", "10.20.0.6")),
    ]


async def test_proxy_resolves_the_name_itself(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配了出口代理时照样先校验地址，但不钉 IP：代理自己解析、再校验一次。"""
    _resolve_to(monkeypatch, "10.20.0.5")
    proxied = {"egress_proxy_url": "http://smokescreen.test:4750", **PRIVATE}
    access = await check_access(test_settings.model_copy(update=proxied), METADATA_URL)
    assert (access.proxy_url, access.pinned) == ("http://smokescreen.test:4750", ())


@pytest.mark.parametrize("ip", ["10.30.0.5", "127.0.0.1", "169.254.169.254"])
async def test_store_on_a_forbidden_address_is_refused(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch, ip: str
) -> None:
    _resolve_to(monkeypatch, ip)
    with pytest.raises(TargetNotAllowedError):
        await check_access(test_settings.model_copy(update=PRIVATE), METADATA_URL)


async def test_local_store_needs_the_development_switch(
    store: StoreServer, test_settings: Settings, tmp_path: Path
) -> None:
    """本机的仓库只有开发环境开了 ALLOW_PRIVATE_EGRESS_IN_DEV 才能连；别的环境开了也不算。"""
    settings = store.settings(test_settings, tmp_path)
    assert await check_access(settings, *store_urls(settings)) == DIRECT
    for closed in ({"allow_private_egress_in_dev": False}, {"app_env": "staging"}):
        with pytest.raises(TargetNotAllowedError):
            await check_access(settings.model_copy(update=closed), *store_urls(settings))


# ---------------------------------------------------------------- 建连


def _port(server: StoreServer) -> int:
    return int(server.url.rpartition(":")[2])


def _pinned(server: StoreServer, *ips: str) -> StoreAccess:
    origin = f"http://dl.store.test:{_port(server)}"
    target = CheckedTarget(
        url=origin,
        origin=origin,
        scheme="http",
        host="dl.store.test",
        port=_port(server),
        resolved_ips=ips,
    )
    return StoreAccess(proxy_url=None, ca_bundle=None, pinned=(target,))


def test_pinned_connection_does_not_resolve_again(store: StoreServer) -> None:
    """dl.store.test 解析不到，连得上说明用的是钉住的 IP；第一个连不上时试下一个。"""
    access = _pinned(store, "127.0.0.2", "127.0.0.1")
    url = f"{access.pinned[0].origin}/{TIMESTAMP_FILE}"
    with open_fetcher(access, seconds=20) as fetcher:
        assert fetcher.download_bytes(url, 10_000) == store.repo.files[TIMESTAMP_FILE]


def test_requests_go_through_the_proxy(store: StoreServer) -> None:
    """拿本机服务器当代理：它收到的是带完整地址的请求。"""
    access = StoreAccess(proxy_url=store.url, ca_bundle=None, pinned=())
    url = "http://dl.store.test/metadata/timestamp.json"
    with open_fetcher(access, seconds=20) as fetcher, pytest.raises(DownloadHTTPError):
        fetcher.download_bytes(url, 10_000)
    assert store.requests == [url]


def test_proxy_from_the_environment_is_ignored(
    store: StoreServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    with open_fetcher(DIRECT, seconds=20) as fetcher:
        assert fetcher.download_bytes(f"{store.url}/{TIMESTAMP_FILE}", 10_000)


def test_unreadable_ca_bundle_is_a_download_error(tmp_path: Path) -> None:
    access = StoreAccess(proxy_url=None, ca_bundle=str(tmp_path / "none.pem"), pinned=())
    with pytest.raises(DownloadError, match="TOOLHUB_CA_BUNDLE"), open_fetcher(access, seconds=1):
        pytest.fail("证书读不到，不该打开")


# ---------------------------------------------------------------- 响应


class _Body(httpx.SyncByteStream):
    """一块一块给的响应体，记下给了几块。"""

    def __init__(self, chunks: Callable[[], Iterator[bytes]]) -> None:
        self._chunks = chunks
        self.sent = 0

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._chunks():
            self.sent += 1
            yield chunk


def _fetcher(
    handler: Callable[[httpx.Request], httpx.Response], *, seconds: float = 20
) -> StoreFetcher:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return StoreFetcher(client, deadline=time.monotonic() + seconds)


def _raising(error: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise error

    return handler


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx.ConnectTimeout("t"), SlowRetrievalError),
        (httpx.ReadTimeout("t"), SlowRetrievalError),
        (httpx.ConnectError("refused"), DownloadError),
        (httpx.ProxyError("denied"), DownloadError),
    ],
    ids=["connect-timeout", "read-timeout", "refused", "proxy"],
)
def test_connection_errors_become_download_errors(
    error: Exception, expected: type[DownloadError]
) -> None:
    with pytest.raises(expected):
        _fetcher(_raising(error)).download_bytes(METADATA_URL, 100)


@pytest.mark.parametrize(
    ("error", "expected"),
    [(httpx.ReadError("reset"), DownloadError), (httpx.ReadTimeout("t"), SlowRetrievalError)],
    ids=["reset", "stalled"],
)
def test_body_that_breaks_halfway(error: Exception, expected: type[DownloadError]) -> None:
    def chunks() -> Iterator[bytes]:
        yield b"half"
        raise error

    with pytest.raises(expected):
        _fetcher(lambda _: httpx.Response(200, stream=_Body(chunks))).download_bytes(
            METADATA_URL, 100
        )


def _endless(pause: float = 0.0) -> _Body:
    def chunks() -> Iterator[bytes]:
        while True:
            time.sleep(pause)
            yield b"x" * 100_000

    return _Body(chunks)


def test_oversized_body_is_cut_off_while_downloading() -> None:
    """不等下完就停：对方一直发，也只读到上限。"""
    body = _endless()
    with pytest.raises(DownloadLengthMismatchError):
        _fetcher(lambda _: httpx.Response(200, stream=body)).download_bytes(METADATA_URL, 250_000)
    assert body.sent <= 4


def test_slow_body_runs_into_the_total_deadline() -> None:
    """每次读都没超时，合起来也不能一直拖着。"""
    body = _endless(pause=0.02)
    fetcher = _fetcher(lambda _: httpx.Response(200, stream=body), seconds=0.1)
    with pytest.raises(SlowRetrievalError):
        fetcher.download_bytes(METADATA_URL, 10**9)
    with pytest.raises(SlowRetrievalError):  # 过了期限，后面的文件也不再请求
        fetcher.download_bytes(METADATA_URL, 10**9)


def test_bytes_are_kept_as_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """哈希按传输的原样字节算：请求时说明不要压缩，收到标着压缩的也不解开。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Accept-Encoding"])
        body = _Body(lambda: iter([b"\x1f\x8bnot"]))
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=body)

    monkeypatch.setattr(fetcher_module, "_transport", lambda _: httpx.MockTransport(handler))
    with open_fetcher(DIRECT, seconds=20) as fetcher:
        assert fetcher.download_bytes(METADATA_URL, 100) == b"\x1f\x8bnot"
    assert seen == ["identity"]
