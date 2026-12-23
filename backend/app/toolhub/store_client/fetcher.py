"""从仓库下载元数据和目标文件（docs/design/store-v1.md 6.1、6.2）。

python-tuf 的 ngclient 是同步代码，这里也用同步的 httpx，由调用方放到线程里跑。出网和 MCP、HTTP
请求节点同一套设置：

- 地址先过 check_target_url（协议、端口、解析出的 IP），配了 EGRESS_PROXY_URL 就经出口代理。没配的
  只有开发环境，这时直连并钉住校验过的 IP；
- 开发环境开了 ALLOW_PRIVATE_EGRESS_IN_DEV 时不校验地址，本机的仓库才连得上；
- TLS 另加载 TOOLHUB_CA_BUNDLE 里的私有 CA；不读环境变量里的代理和证书；
- 不跟随重定向，200 以外的响应都算失败；
- 长度和哈希按传输的原样字节算，所以请求时说明不要压缩；
- 每次读最多等 30 秒，整个 fetcher 另有总期限：对方一点一点地发，也占不住同步的锁。
"""

from __future__ import annotations

import asyncio
import ssl
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from http import HTTPStatus

import httpx
from tuf.api.exceptions import DownloadError, DownloadHTTPError, SlowRetrievalError
from tuf.ngclient import FetcherInterface

from app.core.config import Settings
from app.toolhub.execution import egress
from app.toolhub.execution.egress import CheckedTarget

__all__ = ["StoreAccess", "StoreFetcher", "check_access", "open_fetcher", "store_urls"]

CONNECT_TIMEOUT_SECONDS = 5.0
READ_TIMEOUT_SECONDS = 30.0
CHUNK_BYTES = 64 * 1024
_HEADERS = {"Accept-Encoding": "identity", "User-Agent": "agent-platform-store-client"}


@dataclass(frozen=True, slots=True)
class StoreAccess:
    """校验过的仓库地址怎么连。pinned 是直连时要钉住的，经代理或者不校验地址时为空。"""

    proxy_url: str | None
    ca_bundle: str | None
    pinned: tuple[CheckedTarget, ...]


def store_urls(settings: Settings) -> tuple[str, str]:
    """（元数据的地址，目标文件的地址）。启用仓库时启动就校验过两个都配了。"""
    metadata_url = settings.toolhub_store_metadata_url
    targets_url = settings.toolhub_store_targets_url
    if metadata_url is None or targets_url is None:
        raise RuntimeError("没有配置仓库的地址")
    return metadata_url, targets_url


async def check_access(settings: Settings, *urls: str) -> StoreAccess:
    """地址不允许访问时抛 TargetNotAllowedError，它的说明里没有完整地址。"""
    targets: Sequence[CheckedTarget] = ()
    if not (settings.app_env == "dev" and settings.allow_private_egress_in_dev):
        targets = await asyncio.gather(*(egress.check_target_url(url, settings) for url in urls))
    proxy_url = settings.egress_proxy_url
    return StoreAccess(
        proxy_url=proxy_url,
        ca_bundle=settings.toolhub_ca_bundle,
        pinned=() if proxy_url else tuple(targets),
    )


class _PinnedTransport(httpx.BaseTransport):
    """直连（只限开发环境）：请求地址换成校验过的 IP，Host 头和 TLS 的主机名不变。"""

    def __init__(self, inner: httpx.BaseTransport, targets: Sequence[CheckedTarget]) -> None:
        self._inner = inner
        self._targets = {target.origin: target for target in targets}

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        target = self._targets[egress.origin_of(str(request.url))]
        failure: httpx.TransportError | None = None
        for ip in target.resolved_ips:
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=ip),
                headers=request.headers,
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": target.host},
            )
            try:
                return self._inner.handle_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                failure = exc
        raise httpx.ConnectError("解析出的 IP 都连不上", request=request) from failure

    def close(self) -> None:
        self._inner.close()


@lru_cache(maxsize=2)
def _ssl_context(ca_bundle: str | None) -> ssl.SSLContext:
    """进程里只加载一次信任库：目录页会同时取几十个图标，每个都重新加载太慢。"""
    if ca_bundle is None:
        return httpx.create_ssl_context(trust_env=False)
    context = ssl.create_default_context()
    try:
        context.load_verify_locations(cafile=ca_bundle)
    except OSError as exc:
        raise DownloadError("读不到 TOOLHUB_CA_BUNDLE 里的证书") from exc
    return context


def _transport(access: StoreAccess) -> httpx.BaseTransport:
    transport = httpx.HTTPTransport(
        verify=_ssl_context(access.ca_bundle), trust_env=False, proxy=access.proxy_url
    )
    return _PinnedTransport(transport, access.pinned) if access.pinned else transport


class StoreFetcher(FetcherInterface):
    """给 ngclient 用的 fetcher；下载单个文件用基类的 download_bytes，边下边限长。

    只抛 python-tuf 的 DownloadError 系列：_fetch 里的由基类转换，读响应体时的在 _chunks 里转换。
    """

    def __init__(self, client: httpx.Client, *, deadline: float) -> None:
        self._client = client
        self._deadline = deadline  # time.monotonic() 的时刻

    def _check_deadline(self) -> None:
        if time.monotonic() > self._deadline:
            raise SlowRetrievalError("下载超过了总期限")

    def _fetch(self, url: str) -> Iterator[bytes]:
        self._check_deadline()
        try:
            response = self._client.send(self._client.build_request("GET", url), stream=True)
        except httpx.TimeoutException as exc:
            raise SlowRetrievalError("建连或等响应超时") from exc
        if response.status_code != HTTPStatus.OK:
            response.close()
            raise DownloadHTTPError(f"HTTP {response.status_code}", response.status_code)
        return self._chunks(response)

    def _chunks(self, response: httpx.Response) -> Iterator[bytes]:
        try:
            for chunk in response.iter_raw(CHUNK_BYTES):
                self._check_deadline()
                yield chunk
        except httpx.TimeoutException as exc:
            raise SlowRetrievalError("读响应超时") from exc
        except httpx.HTTPError as exc:
            raise DownloadError("读响应时连接断了") from exc
        finally:
            response.close()


@contextmanager
def open_fetcher(access: StoreAccess, *, seconds: float) -> Iterator[StoreFetcher]:
    """seconds 是总期限，从打开时算起。"""
    timeout = httpx.Timeout(READ_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS)
    with httpx.Client(
        transport=_transport(access),
        headers=_HEADERS,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        yield StoreFetcher(client, deadline=time.monotonic() + seconds)
