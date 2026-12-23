"""查 TXT 记录（docs/design/store-v1.md 4.3）：对着本机的 UDP 假 DNS 服务器，不发真实的查询。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable

import dns.flags
import dns.message
import dns.rcode
import dns.rrset
import pytest

from app.publishers.dns import DnsLookupError, SystemTxtResolver

pytestmark = pytest.mark.unit
NAME = "_agentpkg-challenge.example.test"
TIMEOUT = 0.5

type Answer = Callable[[dns.message.QueryMessage], dns.message.Message | None]


class FakeDnsServer(asyncio.DatagramProtocol):
    """answer 按查询给出响应，返回空就是不回（模拟超时）。queries 记下收到的名字。"""

    def __init__(self) -> None:
        self.answer: Answer = lambda query: None
        self.queries: list[str] = []
        self.address = ""

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport
        host, port = transport.get_extra_info("sockname")
        self.address = f"{host}:{port}"

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        query = dns.message.from_wire(data)
        assert isinstance(query, dns.message.QueryMessage)
        self.queries.append(query.question[0].name.to_text())
        response = self.answer(query)
        if response is not None:
            self.transport.sendto(response.to_wire(), addr)

    def reply(self, *records: str, rcode: dns.rcode.Rcode = dns.rcode.NOERROR) -> None:
        """records 是 TXT 的文本写法，如 '"第一段" "第二段"'。"""

        def answer(query: dns.message.QueryMessage) -> dns.message.Message:
            response = dns.message.make_response(query)
            response.flags |= dns.flags.RA
            response.set_rcode(rcode)
            if records:
                name = query.question[0].name
                response.answer.append(dns.rrset.from_text(name, 60, "IN", "TXT", *records))
            return response

        self.answer = answer


@pytest.fixture
async def server() -> AsyncIterator[FakeDnsServer]:
    loop = asyncio.get_running_loop()
    transport, protocol = await loop.create_datagram_endpoint(
        FakeDnsServer, local_addr=("127.0.0.1", 0)
    )
    try:
        yield protocol
    finally:
        transport.close()


async def _txt(server: FakeDnsServer) -> list[str]:
    return await SystemTxtResolver([server.address], TIMEOUT).txt(NAME)


async def test_returns_every_record_with_its_parts_joined(server: FakeDnsServer) -> None:
    server.reply('"v=spf1 -all"', '"agentpkg-" "verification=" "test-token"')
    assert sorted(await _txt(server)) == ["agentpkg-verification=test-token", "v=spf1 -all"]
    assert server.queries == [f"{NAME}."]


async def test_bytes_that_are_not_utf8_do_not_break_the_lookup(server: FakeDnsServer) -> None:
    server.reply(r'"\255\254"')
    assert await _txt(server) == ["\ufffd\ufffd"]


@pytest.mark.parametrize("rcode", [dns.rcode.NXDOMAIN, dns.rcode.NOERROR])
async def test_missing_domain_or_record_is_an_empty_list(
    server: FakeDnsServer, rcode: dns.rcode.Rcode
) -> None:
    server.reply(rcode=rcode)
    assert await _txt(server) == []


@pytest.mark.parametrize("rcode", [dns.rcode.SERVFAIL, dns.rcode.REFUSED])
async def test_server_failure_is_an_error(server: FakeDnsServer, rcode: dns.rcode.Rcode) -> None:
    server.reply(rcode=rcode)
    with pytest.raises(DnsLookupError):
        await _txt(server)


async def test_silent_server_times_out(server: FakeDnsServer) -> None:
    started = time.perf_counter()
    with pytest.raises(DnsLookupError, match=NAME):
        await _txt(server)
    assert time.perf_counter() - started < 4 * TIMEOUT
    assert server.queries


async def test_name_that_is_too_long_is_an_error() -> None:
    with pytest.raises(DnsLookupError):
        await SystemTxtResolver(["192.0.2.1"], TIMEOUT).txt(f"{'a' * 64}.test")


@pytest.mark.parametrize(
    "value", ["192.0.2.1", "192.0.2.1:5353", "2001:db8::1", "[2001:db8::1]", "[2001:db8::1]:5353"]
)
def test_nameserver_can_have_a_port(value: str) -> None:
    SystemTxtResolver([value], TIMEOUT)


@pytest.mark.parametrize("value", ["dns.example.test", "192.0.2.1:", "192.0.2.1:dns", "192.0.2"])
def test_bad_nameserver_fails_at_startup(value: str) -> None:
    with pytest.raises(ValueError, match="DNS 服务器"):
        SystemTxtResolver([value], TIMEOUT)
