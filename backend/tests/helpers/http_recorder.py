"""契约回放测试辅助工具（对应 docs/architecture.md 第 19 章模型适配器录制回放测试）。"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.utils.json_util import dumps_bytes, loads


@dataclass(frozen=True, slots=True)
class RecordedExchange:
    """单次 HTTP 请求/响应录制记录。"""

    method: str
    url: str
    status_code: int
    headers: dict[str, str]
    body: bytes


class ReplayTransport(httpx.AsyncBaseTransport):
    """按录制 cassette 顺序回放上游 HTTP 响应的 httpx 传输层，用于离线契约测试。"""

    def __init__(self, exchanges: list[RecordedExchange]) -> None:
        self._queue = list(exchanges)
        self.recorded_requests: list[httpx.Request] = []

    @classmethod
    def from_json_file(cls, path: pathlib.Path) -> ReplayTransport:
        raw_list: list[dict[str, Any]] = loads(path.read_bytes())
        exchanges: list[RecordedExchange] = []
        for item in raw_list:
            body_obj = item.get("body", "")
            if isinstance(body_obj, str):
                body_bytes = body_obj.encode("utf-8")
            else:
                body_bytes = dumps_bytes(body_obj)
            exchanges.append(
                RecordedExchange(
                    method=str(item["method"]).upper(),
                    url=str(item["url"]),
                    status_code=int(item.get("status_code", 200)),
                    headers={str(k): str(v) for k, v in item.get("headers", {}).items()},
                    body=body_bytes,
                )
            )
        return cls(exchanges)

    @property
    def remaining(self) -> int:
        return len(self._queue)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.recorded_requests.append(request)
        if not self._queue:
            raise AssertionError(f"录制队列已耗尽，收到预期外请求: {request.method} {request.url}")
        expected = self._queue.pop(0)
        if expected.method != request.method.upper() or expected.url != str(request.url):
            raise AssertionError(
                f"契约回放不匹配: 预期 {expected.method} {expected.url}，"
                f"实际 {request.method} {request.url}"
            )
        return httpx.Response(
            status_code=expected.status_code,
            headers=expected.headers,
            content=expected.body,
            request=request,
        )
