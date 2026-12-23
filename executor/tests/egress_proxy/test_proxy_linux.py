"""端到端：经真的 sandbox.sock 走 CONNECT（6.2、13.2）。要 Unix socket，标 linux。

上游是本机的测试服务；解析器、地址策略、连接器都是注入的（见 support.py），不连任何外部主机。
授权经真的 control.sock 登记和撤销。
"""

from __future__ import annotations

import asyncio

import pytest

from app.egress_proxy.proxy import Timeouts
from app.egress_proxy.registry import Limits
from app.egress_proxy.request import ESTABLISHED, HEAD_MAX_BYTES
from tests.egress_proxy.conftest import MakeProxy
from tests.egress_proxy.support import (
    OTHER_TOKEN,
    PUBLIC,
    TOKEN,
    UNREACHABLE,
    WAIT_SECONDS,
    Harness,
    secrets_of,
)

pytestmark = pytest.mark.linux

PAYLOAD = bytes(range(256)) * 400  # 100 KiB


# ---------------------------------------------------------------- 放行


async def test_allowed_domain_tunnels_both_ways(harness: Harness) -> None:
    await harness.register()
    reply = await harness.connect("api.example.test:443")
    assert (reply.status, reply.head) == (200, ESTABLISHED)
    assert await reply.echo(b"hello") == b"hello"
    assert await reply.echo(PAYLOAD) == PAYLOAD
    reply.writer.write_eof()
    assert await reply.closed() == b""
    record = await harness.logs.tunnel("ok")
    assert record["execution_id"] == "exec-1"
    assert (record["host"], record["port"]) == ("api.example.test", 443)
    assert record["bytes_up"] == record["bytes_down"] == len(b"hello") + len(PAYLOAD)
    assert harness.dns.calls == ["api.example.test"]
    assert harness.net.calls == [PUBLIC]


async def test_host_is_normalized_before_matching(harness: Harness) -> None:
    await harness.register()
    reply = await harness.connect("API.Example.TEST.:443")
    assert reply.status == 200
    assert harness.dns.calls == ["api.example.test"]


async def test_one_level_wildcard(harness: Harness) -> None:
    await harness.register(domains=("*.example.test",))
    assert (await harness.connect("a.example.test:443")).status == 200
    assert (await harness.connect("a.b.example.test:443")).status == 403
    assert (await harness.connect("example.test:443")).status == 403
    assert harness.dns.calls == ["a.example.test"]


async def test_data_sent_before_the_200_is_forwarded(harness: Harness) -> None:
    await harness.register()
    reply = await harness.connect(early=b"early bytes")
    assert reply.status == 200
    assert await asyncio.wait_for(reply.reader.readexactly(11), WAIT_SECONDS) == b"early bytes"


async def test_addresses_are_tried_in_order_after_one_lookup(harness: Harness) -> None:
    await harness.register(domains=("two.example.test",))
    reply = await harness.connect("two.example.test:443")
    assert reply.status == 200
    assert harness.dns.calls == ["two.example.test"]
    assert harness.net.calls == [UNREACHABLE, PUBLIC]


# ---------------------------------------------------------------- 拒绝


@pytest.mark.parametrize(
    ("method", "target", "status", "result"),
    [
        ("CONNECT", "other.example.test:443", 403, "denied_domain"),
        ("CONNECT", "api.example.test.attacker.test:443", 403, "denied_domain"),
        ("CONNECT", "api.example.test:80", 403, "denied_port"),
        ("CONNECT", "api.example.test:22", 403, "denied_port"),
        ("GET", "http://api.example.test/", 403, "denied_method"),
        ("CONNECT", "203.0.113.10:443", 403, "denied_ip_literal"),
        ("CONNECT", "[2001:db8::1]:443", 403, "denied_ip_literal"),
        ("CONNECT", "2130706433:443", 403, "denied_ip_literal"),
        ("CONNECT", "0x7f000001:443", 403, "denied_ip_literal"),
        ("CONNECT", "api.example.test", 400, "bad_request"),
        ("CONNECT", "bad_host.example.test:443", 400, "bad_request"),
    ],
)
async def test_denied_before_any_lookup(
    harness: Harness, method: str, target: str, status: int, result: str
) -> None:
    await harness.register()
    reply = await harness.connect(target, method=method)
    assert reply.status == status
    assert reply.head.endswith(b"Connection: close\r\n\r\n")
    assert reply.body.endswith(b"\n") and reply.body.count(b"\n") == 1
    record = await harness.logs.tunnel(result)
    assert record["execution_id"] == "exec-1"
    assert harness.dns.calls == []
    assert harness.net.calls == []


async def test_non_ascii_host_is_400(harness: Harness) -> None:
    await harness.register()
    raw = "CONNECT 例子.example.test:443 HTTP/1.1\r\n\r\n".encode()
    assert (await harness.send(raw)).status == 400


async def test_oversized_head_is_400(harness: Harness) -> None:
    await harness.register()
    raw = b"CONNECT api.example.test:443 HTTP/1.1\r\nX-Pad: " + b"a" * HEAD_MAX_BYTES
    assert (await harness.send(raw)).status == 400
    assert harness.dns.calls == []


async def test_slow_head_is_408(make_proxy: MakeProxy) -> None:
    harness = await make_proxy(timeouts=Timeouts(head=0.2))
    reply = await harness.send(b"CONNECT api.example.test:443 HTTP/1.1\r\n")
    assert reply.status == 408
    await harness.logs.tunnel("head_timeout")


@pytest.mark.parametrize(
    ("token", "user"),
    [(None, "exec"), ("wrong-token", "exec"), (TOKEN, "root"), (OTHER_TOKEN, "exec")],
)
async def test_bad_credentials_are_407(harness: Harness, token: str | None, user: str) -> None:
    await harness.register()
    reply = await harness.connect(token=token, user=user)
    assert reply.status == 407
    assert b'\r\nProxy-Authenticate: Basic realm="sandbox"\r\n' in reply.head
    record = await harness.logs.tunnel("auth_failed")
    assert record["execution_id"] == "-"
    assert harness.dns.calls == []


async def test_another_executions_token_cannot_reach_its_domains(harness: Harness) -> None:
    await harness.register(TOKEN, "exec-1", domains=("api.example.test",))
    await harness.register(OTHER_TOKEN, "exec-2", domains=("a.example.test",))
    reply = await harness.connect("api.example.test:443", token=OTHER_TOKEN)
    assert reply.status == 403
    assert (await harness.logs.tunnel("denied_domain"))["execution_id"] == "exec-2"


async def test_a_private_address_in_the_answer_denies_it_all(harness: Harness) -> None:
    await harness.register(domains=("mixed.example.test", "doc.example.test"))
    assert (await harness.connect("mixed.example.test:443")).status == 403
    assert (await harness.connect("doc.example.test:443")).status == 403
    await harness.logs.tunnel("denied_address", count=2)
    assert harness.net.calls == []


@pytest.mark.parametrize("host", ["unknown.example.test", "empty.example.test"])
async def test_lookup_failure_is_502(harness: Harness, host: str) -> None:
    await harness.register(domains=(host,))
    assert (await harness.connect(f"{host}:443")).status == 502
    await harness.logs.tunnel("resolve_failed")


async def test_all_addresses_unreachable_is_502(harness: Harness) -> None:
    await harness.register(domains=("down.example.test",))
    assert (await harness.connect("down.example.test:443")).status == 502
    await harness.logs.tunnel("connect_failed")
    assert harness.net.calls == [UNREACHABLE]


# ---------------------------------------------------------------- 撤销、替换、过期


async def test_revoke_closes_in_flight_tunnels(harness: Harness) -> None:
    await harness.register()
    reply = await harness.connect()
    assert await reply.echo(b"before") == b"before"
    await harness.revoke()
    assert await reply.closed() == b""
    record = await harness.logs.tunnel("revoked")
    assert record["bytes_up"] == len(b"before")
    assert (await harness.connect()).status == 407


async def test_registering_again_replaces_the_token(harness: Harness) -> None:
    await harness.register(TOKEN)
    old = await harness.connect(token=TOKEN)
    assert old.status == 200
    await harness.register(OTHER_TOKEN)
    assert await old.closed() == b""
    await harness.logs.tunnel("replaced")
    assert (await harness.connect(token=TOKEN)).status == 407
    assert (await harness.connect(token=OTHER_TOKEN)).status == 200


async def test_expired_grants_close_tunnels_and_refuse_new_ones(harness: Harness) -> None:
    await harness.register(expires_in=0.5)
    reply = await harness.connect()
    assert reply.status == 200
    assert await reply.closed() == b""
    await harness.logs.tunnel("expired")
    assert (await harness.connect()).status == 407


# ---------------------------------------------------------------- 限额


async def test_tunnels_per_token(make_proxy: MakeProxy) -> None:
    harness = await make_proxy(limits=Limits(tunnels_per_token=2))
    await harness.register()
    first = await harness.connect()
    assert first.status == 200
    assert (await harness.connect()).status == 200
    assert (await harness.connect()).status == 429
    await harness.logs.tunnel("limit_tunnels")
    first.writer.write_eof()
    assert await first.closed() == b""
    await harness.logs.tunnel("ok")
    assert (await harness.connect()).status == 200


async def test_bytes_per_token(make_proxy: MakeProxy) -> None:
    harness = await make_proxy(limits=Limits(bytes_per_token=1000))
    await harness.register()
    reply = await harness.connect()
    assert await reply.echo(b"x" * 400) == b"x" * 400  # 两个方向合计 800
    reply.writer.write(b"y" * 400)
    assert await reply.closed() == b""
    record = await harness.logs.tunnel("limit_bytes")
    assert (record["bytes_up"], record["bytes_down"]) == (400, 400)
    again = await harness.connect()
    assert again.status == 403
    assert await harness.logs.tunnel("limit_bytes", count=2)
    assert await harness.echo.finished(1) == [400]  # 超出的那一块没有转发出去


async def test_idle_tunnels_are_closed(make_proxy: MakeProxy) -> None:
    harness = await make_proxy(limits=Limits(idle_seconds=0.3))
    await harness.register()
    reply = await harness.connect()
    for _ in range(4):  # 有数据就不算空闲
        await asyncio.sleep(0.1)
        assert await reply.echo(b"ping") == b"ping"
    assert await reply.closed() == b""
    record = await harness.logs.tunnel("idle")
    assert record["bytes_up"] == record["bytes_down"] == len(b"ping") * 4


async def test_tunnels_total(make_proxy: MakeProxy) -> None:
    harness = await make_proxy(limits=Limits(tunnels_total=1))
    await harness.register(TOKEN, "exec-1")
    await harness.register(OTHER_TOKEN, "exec-2")
    assert (await harness.connect(token=TOKEN)).status == 200
    assert (await harness.connect(token=OTHER_TOKEN)).status == 503
    await harness.logs.tunnel("limit_total")


# ---------------------------------------------------------------- 日志和响应里没有凭据


async def test_credentials_never_show_up_in_logs_or_responses(harness: Harness) -> None:
    await harness.register(TOKEN, "exec-1")
    await harness.register(OTHER_TOKEN, "exec-2", domains=("a.example.test",))
    replies = [
        await harness.connect(),
        await harness.connect("other.example.test:443"),
        await harness.connect(token="wrong-token"),
        await harness.connect("http://api.example.test/?key=query-secret-value", method="GET"),
        await harness.connect("user:userinfo-secret-value@api.example.test:443"),
        await harness.connect("a.example.test:443", token=OTHER_TOKEN),
    ]
    assert [reply.status for reply in replies] == [200, 403, 407, 403, 403, 200]
    await harness.revoke("exec-1")
    await harness.revoke("exec-2")
    await harness.logs.tunnel("revoked", count=2)
    text = harness.logs.formatted() + "".join(repr(r.head + r.body) for r in replies)
    for secret in [*secrets_of(TOKEN, OTHER_TOKEN), "query-secret-value", "userinfo-secret"]:
        assert secret not in text
    assert "exec-1" in text and "api.example.test" in text
