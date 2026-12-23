"""store-worker 怎么调自动检查（docs/design/store-v1.md 4.6）。

配了 STORE_CHECKER_URL 时请求 store-checker；没配时（只用于开发）在本机起一个进程，制品从标准输入
进去，JSON 报告从标准输出出来。连不上、超时、响应不合约定都抛 CheckFailedError，由任务重试。
"""

from __future__ import annotations

import asyncio

import httpx

from app.checker.contracts import CheckReport, CheckRunner
from app.checker.launch import check_in_process
from app.checker.report import (
    REPORT_MAX_BYTES,
    CheckFailedError,
    CheckTimeoutError,
    parse_report,
)
from app.checker.settings import CheckerSettings
from app.config import StoreSettings

CONNECT_TIMEOUT_SECONDS = 5
# 不要压缩，收到的也不解压：大小限的就是收到的字节数
_HEADERS = {"Content-Type": "application/octet-stream", "Accept-Encoding": "identity"}


class HttpCheckRunner:
    """store-checker 解析过不受信的内容，所以它的响应也限大小、限时间，不跟随跳转。"""

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/v1/checks"
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    async def run(self, package: bytes) -> CheckReport:
        try:
            async with asyncio.timeout(self._timeout_seconds):
                body = await self._request(package)
        except TimeoutError:
            raise CheckTimeoutError(
                f"store-checker 超过 {self._timeout_seconds:g} 秒没有回"
            ) from None
        except httpx.HTTPError as exc:
            raise CheckFailedError("连不上 store-checker，或者连接中途断了") from exc
        return parse_report(body)

    async def _request(self, package: bytes) -> bytes:
        # trust_env=False：这是内网地址，不走环境变量里的代理
        timeout = httpx.Timeout(self._timeout_seconds, connect=CONNECT_TIMEOUT_SECONDS)
        async with (
            httpx.AsyncClient(
                transport=self._transport, timeout=timeout, trust_env=False
            ) as client,
            client.stream("POST", self._url, content=package, headers=_HEADERS) as response,
        ):
            if response.status_code != httpx.codes.OK:
                raise CheckFailedError(f"store-checker 返回 {response.status_code}")
            received = bytearray()
            async for chunk in response.aiter_raw():
                received += chunk
                if len(received) > REPORT_MAX_BYTES:
                    raise CheckFailedError("检查报告太大")
            return bytes(received)


class LocalCheckRunner:
    """在本机起检查进程。没有 store-checker 的隔离，只用于开发。"""

    def __init__(self, settings: CheckerSettings) -> None:
        self._settings = settings

    async def run(self, package: bytes) -> CheckReport:
        return await check_in_process(package, self._settings)


def build_check_runner(settings: StoreSettings) -> CheckRunner:
    if settings.checker_url is not None:
        return HttpCheckRunner(settings.checker_url, settings.checker_timeout_seconds)
    if settings.app_env == "prod":
        raise ValueError("生产环境必须配置 STORE_CHECKER_URL：不在 store-worker 里解析不受信的包")
    return LocalCheckRunner(CheckerSettings())
