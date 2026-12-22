"""测试用的假 MCP 服务（docs/design/toolhub-v1.md 第 14 节）：SDK 的 lowlevel Server 起在本地。

- 工具列表可以随时改（改描述、删操作），list_tools 按 page_size 分页；
- 每次 tools/call 记下参数和 _meta，handler 可以返回任意结果、睡一会儿（超时、取消）；
- 中间件记下每个请求的 JSON-RPC 方法和请求头，并能按规则改写响应：返回 401、404（会话失效）、
  重定向、超大响应、JSON-RPC 错误；
- legacy_only 时拒绝 server/discover，客户端退回 2025-11-25 的握手；
- 测试里用 allow_loopback monkeypatch execution.egress.check_target_url，只放行环回地址。

服务在测试自己的事件循环里跑 uvicorn：启动最多等 10 秒，退出时停掉（停不下来就强制退出）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
import uvicorn
from mcp.server.lowlevel.server import Server
from mcp.shared.exceptions import MCPError
from mcp_types import (
    INVALID_PARAMS,
    CallToolRequestParams,
    CallToolResult,
    InputRequiredResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)

from app.core.config import Settings
from app.toolhub.execution import egress
from app.toolhub.execution.egress import CheckedTarget

__all__ = [
    "FakeMcpServer",
    "FakeTool",
    "Rule",
    "allow_loopback",
    "loopback_target",
]

START_TIMEOUT_SECONDS = 10.0
STOP_TIMEOUT_SECONDS = 10.0
_POLL_SECONDS = 0.02
_METHOD_NOT_FOUND = -32601

type ToolHandler = Callable[[dict[str, Any]], Awaitable[CallToolResult | InputRequiredResult]]


@dataclass
class FakeTool:
    name: str
    description: str = "测试用的操作"
    input_schema: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {"text": {"type": "string"}}}
    )
    output_schema: dict[str, Any] | None = None
    read_only: bool | None = None
    handler: ToolHandler | None = None

    def to_mcp(self) -> Tool:
        annotations = (
            ToolAnnotations(read_only_hint=self.read_only) if self.read_only is not None else None
        )
        return Tool(
            name=self.name,
            description=self.description,
            input_schema=self.input_schema,
            output_schema=self.output_schema,
            annotations=annotations,
        )


@dataclass
class Rule:
    """中间件的改写规则：rpc_method 为空时对所有 POST 生效；once 时只生效一次。"""

    status: int
    rpc_method: str | None = None
    body: bytes = b""
    headers: list[tuple[bytes, bytes]] = field(default_factory=list)
    chunks: int = 1  # 大于 1 时分块发送、不带 Content-Length
    once: bool = False
    rpc_error: tuple[int, str] | None = None  # 回一个 JSON-RPC 错误（HTTP 200）
    rpc_result: dict[str, Any] | None = None  # 原样回一个结果，绕过 SDK 服务端的检查


@dataclass
class SeenRequest:
    http_method: str
    rpc_method: str | None
    headers: dict[str, str]


def _rpc_of(body: bytes) -> tuple[str | None, Any]:
    try:
        message = json.loads(body)
    except ValueError:
        return None, None
    if isinstance(message, dict):
        return message.get("method"), message.get("id")
    return None, None


async def _respond(send: Any, rule: Rule, rpc_id: Any) -> None:
    body = rule.body
    headers = list(rule.headers)
    if rule.rpc_error is not None:
        code, message = rule.rpc_error
        error = {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}
        body = json.dumps(error).encode()
        headers.append((b"content-type", b"application/json"))
    elif rule.rpc_result is not None:
        body = json.dumps({"jsonrpc": "2.0", "id": rpc_id, "result": rule.rpc_result}).encode()
        headers.append((b"content-type", b"application/json"))
    if rule.chunks <= 1:
        headers.append((b"content-length", str(len(body)).encode()))
    await send({"type": "http.response.start", "status": rule.status, "headers": headers})
    size = max(len(body) // max(rule.chunks, 1), 1)
    pieces = [body[index : index + size] for index in range(0, len(body), size)] or [b""]
    last = len(pieces) - 1
    for index, piece in enumerate(pieces):
        await send({"type": "http.response.body", "body": piece, "more_body": index < last})


class _Recorder:
    """ASGI 中间件：记请求，按规则改写响应，其余原样交给 SDK 的应用。"""

    def __init__(self, app: Any, fake: FakeMcpServer) -> None:
        self._app = app
        self._fake = fake

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        body = b""
        more = True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        headers = {key.decode().lower(): value.decode() for key, value in scope["headers"]}
        rpc_method, rpc_id = _rpc_of(body)
        self._fake.requests.append(SeenRequest(scope["method"], rpc_method, headers))
        rule = self._fake.match(scope["method"], rpc_method, headers)
        if rule is not None:
            await _respond(send, rule, rpc_id)
            return
        replayed = False

        async def replay() -> dict[str, Any]:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return dict(await receive())

        await self._app(scope, replay, send)


class FakeMcpServer:
    def __init__(
        self,
        *,
        tools: list[FakeTool] | None = None,
        legacy_only: bool = False,
        stateless: bool = False,
        page_size: int | None = None,
        required_authorization: str | None = None,
    ) -> None:
        self.tools: dict[str, FakeTool] = {tool.name: tool for tool in tools or [FakeTool("echo")]}
        self.legacy_only = legacy_only
        self.page_size = page_size
        self.required_authorization = required_authorization
        self.calls: list[CallToolRequestParams] = []
        self.requests: list[SeenRequest] = []
        self.rules: list[Rule] = []
        self.url = ""
        self._stateless = stateless
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------ MCP 处理

    async def _list_tools(self, ctx: Any, params: PaginatedRequestParams | None) -> ListToolsResult:
        tools = [tool.to_mcp() for tool in self.tools.values()]
        if self.page_size is None:
            return ListToolsResult(tools=tools)
        start = int(params.cursor) if params is not None and params.cursor else 0
        end = start + self.page_size
        next_cursor = str(end) if end < len(tools) else None
        return ListToolsResult(tools=tools[start:end], next_cursor=next_cursor)

    async def _call_tool(
        self, ctx: Any, params: CallToolRequestParams
    ) -> CallToolResult | InputRequiredResult:
        self.calls.append(params)
        tool = self.tools.get(params.name)
        if tool is None:
            raise MCPError(INVALID_PARAMS, f"Unknown tool: {params.name}")
        arguments = dict(params.arguments or {})
        if tool.handler is not None:
            return await tool.handler(arguments)
        text = json.dumps(arguments, ensure_ascii=False)
        return CallToolResult(content=[TextContent(text=text)])

    def _input_schema(self, name: str) -> dict[str, Any] | None:
        tool = self.tools.get(name)
        return tool.input_schema if tool is not None else None

    # ------------------------------------------------------------ 中间件的规则

    def _auth_rule(self, http_method: str, headers: dict[str, str]) -> Rule | None:
        if self.required_authorization is None or http_method != "POST":
            return None
        if headers.get("authorization") == self.required_authorization:
            return None
        return Rule(status=401, body=b'{"error":"unauthorized"}')

    def match(
        self, http_method: str, rpc_method: str | None, headers: dict[str, str]
    ) -> Rule | None:
        denied = self._auth_rule(http_method, headers)
        if denied is not None:
            return denied
        if self.legacy_only and rpc_method == "server/discover":
            return Rule(status=200, rpc_error=(_METHOD_NOT_FOUND, "Method not found"))
        if http_method != "POST":
            return None
        rule = next((r for r in self.rules if r.rpc_method in (None, rpc_method)), None)
        if rule is not None and rule.once:
            self.rules.remove(rule)
        return rule

    def count(self, rpc_method: str) -> int:
        return sum(1 for request in self.requests if request.rpc_method == rpc_method)

    def headers_of(self, rpc_method: str) -> list[dict[str, str]]:
        return [request.headers for request in self.requests if request.rpc_method == rpc_method]

    # ------------------------------------------------------------ 起停

    def _app(self) -> Any:
        server: Server[Any] = Server(
            "fake-mcp",
            version="9.9.9",
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
            get_tool_input_schema=self._input_schema,
        )
        return _Recorder(server.streamable_http_app(stateless_http=self._stateless), self)

    async def __aenter__(self) -> FakeMcpServer:
        config = uvicorn.Config(
            self._app(), host="127.0.0.1", port=0, log_level="warning", lifespan="on"
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        async with asyncio.timeout(START_TIMEOUT_SECONDS):
            while not self._server.started:
                if self._task.done():
                    self._task.result()
                await asyncio.sleep(_POLL_SECONDS)
        port = self._server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}/mcp"
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._server is None or self._task is None:
            return
        self._server.should_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(self._task), STOP_TIMEOUT_SECONDS)
        except TimeoutError:
            self._server.force_exit = True
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


def loopback_target(url: str) -> CheckedTarget:
    """本地假服务的校验结果：钉在 127.0.0.1。"""
    port = int(url.rsplit(":", 1)[1].split("/", 1)[0])
    return CheckedTarget(
        url=url,
        origin=f"http://127.0.0.1:{port}",
        scheme="http",
        host="127.0.0.1",
        port=port,
        resolved_ips=("127.0.0.1",),
    )


def allow_loopback(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """放行环回地址（只在测试里）；返回校验过的地址，测试可以核对每次连接前都校验了。

    测试模块里包一层夹具再用：从这里直接导入夹具，ruff 会把参数名当成重定义。
    """
    checked: list[str] = []

    async def check(url: str, settings: Settings) -> CheckedTarget:
        checked.append(url)
        if not url.startswith("http://127.0.0.1:"):
            raise egress.TargetNotAllowedError("测试只放行环回地址", reason=egress.REASON_HOST)
        return loopback_target(url)

    monkeypatch.setattr(egress, "check_target_url", check)
    return checked
