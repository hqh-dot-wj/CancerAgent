"""查 DNS TXT 记录（docs/design/store-v1.md 4.3）。测试注入假的解析器，不发真实的查询。"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from typing import Protocol

import dns.asyncresolver
import dns.exception
import dns.name
import dns.nameserver
import dns.resolver

DNS_PORT = 53
_WITH_PORT = re.compile(r"(\[.+\]|[^:]+):([0-9]+)")


class DnsLookupError(Exception):
    """超时、服务器出错；域名或记录不存在不算出错，返回空列表。"""


class TxtResolver(Protocol):
    async def txt(self, name: str) -> list[str]:
        """一个名字的全部 TXT 值，每条记录的多段已经拼好。"""
        ...


class SystemTxtResolver:
    """用 dnspython 查；nameservers 为空时用系统的 DNS 服务器。

    nameservers 写 IP，可以带端口：192.0.2.1、192.0.2.1:5353、[2001:db8::1]:5353。写错了启动时报错。
    """

    def __init__(self, nameservers: Sequence[str], timeout_seconds: float) -> None:
        self._nameservers = [_parse_nameserver(item) for item in nameservers]
        self._timeout_seconds = timeout_seconds

    async def txt(self, name: str) -> list[str]:
        try:
            # 每次新建：系统的 DNS 设置改了，不用重启 worker
            answer = await self._new_resolver().resolve(
                dns.name.from_text(name), "TXT", lifetime=self._timeout_seconds
            )
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []
        except (dns.exception.DNSException, OSError) as exc:
            raise DnsLookupError(f"查不了 {name} 的 TXT 记录：{type(exc).__name__}") from exc
        return [b"".join(record.strings).decode("utf-8", "replace") for record in answer]

    def _new_resolver(self) -> dns.asyncresolver.Resolver:
        if not self._nameservers:
            return dns.asyncresolver.Resolver()
        resolver = dns.asyncresolver.Resolver(configure=False)
        resolver.nameservers = list(self._nameservers)
        return resolver


def _parse_nameserver(value: str) -> dns.nameserver.Nameserver:
    found = _WITH_PORT.fullmatch(value)
    host, port = found.groups() if found else (value, DNS_PORT)
    try:
        address = ipaddress.ip_address(host.strip("[]"))
        return dns.nameserver.Do53Nameserver(str(address), int(port))
    except ValueError as exc:
        raise ValueError(f"DNS 服务器要写成 IP 或者 IP:端口：{value}") from exc
