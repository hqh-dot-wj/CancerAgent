"""主机名规范化、域名匹配、IP 字面量和地址拒绝名单（6.2、6.3）。纯函数，在哪都能跑。

内网段和元数据地址只在这里用纯函数验证，不去真的连。
"""

from __future__ import annotations

import ipaddress

import pytest

from app.egress_proxy.policy import (
    DENY_NETWORKS,
    AddressPolicy,
    IPAddress,
    IPNetwork,
    domain_matches,
    embedded_ipv4,
    host_well_formed,
    is_ip_literal,
    normalize_host,
    pattern_allowed,
)

PUBLIC = ipaddress.ip_address("203.0.113.10")  # 测试里当作公网的文档地址

# 落在固定的拒绝名单里：就算「是不是公网」那一项说是，也要拒绝
LISTED_V4 = [
    "127.0.0.1",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "100.64.0.1",
    "100.100.100.200",  # 阿里云的元数据地址，在 CGNAT 里
    "169.254.169.254",  # 云元数据地址
    "224.0.0.1",
    "240.0.0.1",
    "255.255.255.255",
]
LISTED_V6 = [
    "::1",
    "fc00::1",
    "fd00:ec2::254",  # AWS 的 IPv6 元数据地址，在 ULA 里
    "fe80::1",
    "fe80::1%eth0",
    "ff02::1",
    "::ffff:10.0.0.1",
    "::ffff:203.0.113.10",  # IPv4 映射整段拒绝，内嵌的是公网也一样
    "::a00:1",  # 已废弃的 IPv4 兼容写法，Python 认为它是全局地址
    "64:ff9b::a00:1",  # NAT64，Python 认为它是全局地址
    "64:ff9b:1::1",
    "2002:a00:1::1",
    "2001:0:4136:e378::1",
]
# 不在固定名单里，靠「不是全局地址的一律拒绝」那一条
NOT_GLOBAL = ["192.0.2.1", "198.51.100.7", "203.0.113.10", "2001:db8::1"]


def everything_public(address: IPAddress) -> bool:
    return True


def only_public(address: IPAddress) -> bool:
    return address == PUBLIC


# ---------------------------------------------------------------- 主机名


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("API.Example.TEST", "api.example.test"),
        ("api.example.test.", "api.example.test"),
        ("xn--fsqu00a.example.test", "xn--fsqu00a.example.test"),
        ("api.example.test..", "api.example.test."),  # 只去掉一个点，剩下的写法不合规
        ("例子.example.test", None),
        ("api.exämple.test", None),
    ],
)
def test_normalize_host(raw: str, expected: str | None) -> None:
    assert normalize_host(raw) == expected


@pytest.mark.parametrize(
    "host",
    [
        "203.0.113.10",
        "[2001:db8::1]",
        "2001:db8::1",
        "[::1]",
        "::1",
        "2130706433",
        "0x7f000001",
        "0x7f.1",
        "127.1",
        "0177.0.0.1",
        "example.123",
        "example.0x1f",
    ],
)
def test_ip_literals(host: str) -> None:
    assert is_ip_literal(host)


@pytest.mark.parametrize(
    "host", ["api.example.test", "1.2.3.4.example.test", "1e100.example", "x0.example.test"]
)
def test_hostnames_are_not_ip_literals(host: str) -> None:
    assert not is_ip_literal(host)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("api.example.test", True),
        ("a-b.example.test", True),
        (f"{'a' * 63}.example.test", True),
        (f"{'a' * 64}.example.test", False),
        (".".join(["a" * 63] * 4), False),  # 255 个字符，超过 253
        ("example", False),
        ("a..example.test", False),
        ("-a.example.test", False),
        ("a-.example.test", False),
        ("a_b.example.test", False),
        ("a b.example.test", False),
        ("api.example.test.", False),
    ],
)
def test_host_well_formed(host: str, expected: bool) -> None:
    assert host_well_formed(host) is expected


# ---------------------------------------------------------------- 域名


@pytest.mark.parametrize(
    ("host", "patterns", "expected"),
    [
        ("api.example.test", ["api.example.test"], True),
        ("api.example.test", ["other.example.test", "api.example.test"], True),
        ("other.example.test", ["api.example.test"], False),
        ("api.example.test.attacker.test", ["api.example.test"], False),
        ("a.example.test", ["*.example.test"], True),
        ("a.b.example.test", ["*.example.test"], False),
        ("example.test", ["*.example.test"], False),
        ("aexample.test", ["*.example.test"], False),
        ("a.example.test.attacker.test", ["*.example.test"], False),
        ("a.example.test", [], False),
    ],
)
def test_domain_matches(host: str, patterns: list[str], expected: bool) -> None:
    assert domain_matches(host, patterns) is expected


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("api.example.test", True),
        ("*.example.test", True),
        ("xn--fsqu00a.example.test", True),
        ("*.test", False),  # 通配后面至少两级
        ("example", False),
        ("*.*.example.test", False),
        ("a.*.example.test", False),
        ("*example.test", False),
        ("API.example.test", False),  # 登记时已经规范化，大写说明 executor 那边出了错
        ("api.example.test.", False),
        ("203.0.113.10", False),
        ("*.203.0.113.10", False),
        ("api.example.0x1f", False),
        ("", False),
    ],
)
def test_pattern_allowed(pattern: str, expected: bool) -> None:
    assert pattern_allowed(pattern) is expected


# ---------------------------------------------------------------- 地址


@pytest.mark.parametrize("text", LISTED_V4 + LISTED_V6)
def test_listed_addresses_are_denied_even_if_public(text: str) -> None:
    address = ipaddress.ip_address(text)
    assert AddressPolicy().denies(address)
    assert AddressPolicy(is_public=everything_public).denies(address)


@pytest.mark.parametrize("network", DENY_NETWORKS, ids=str)
def test_range_boundaries_are_denied(network: IPNetwork) -> None:
    """每个固定网段的首尾地址都被拒绝，含 0.0.0.0 和 ::（连它们等于连本机）。"""
    for address in (network.network_address, network.broadcast_address):
        assert AddressPolicy().denies(address)
        assert AddressPolicy(is_public=everything_public).denies(address)


@pytest.mark.parametrize("text", NOT_GLOBAL)
def test_non_global_addresses_are_denied_by_default(text: str) -> None:
    address = ipaddress.ip_address(text)
    assert AddressPolicy().denies(address)
    assert not AddressPolicy(is_public=everything_public).denies(address)


def test_injected_public_address_is_the_only_one_allowed() -> None:
    policy = AddressPolicy(is_public=only_public)
    assert not policy.denies(PUBLIC)
    assert policy.denies(ipaddress.ip_address("203.0.113.11"))
    assert policy.denies(ipaddress.ip_address("::ffff:203.0.113.10"))


def test_extra_deny_cidrs() -> None:
    extra = (ipaddress.ip_network("203.0.113.0/28"), ipaddress.ip_network("2001:db8:1::/48"))
    policy = AddressPolicy(extra_deny=extra, is_public=everything_public)
    assert policy.denies(ipaddress.ip_address("203.0.113.5"))
    assert policy.denies(ipaddress.ip_address("2001:db8:1::5"))
    assert not policy.denies(ipaddress.ip_address("203.0.113.20"))
    assert not policy.denies(ipaddress.ip_address("2001:db8:2::5"))


def test_one_denied_address_denies_the_whole_answer() -> None:
    policy = AddressPolicy(is_public=only_public)
    assert not policy.denies_any([PUBLIC])
    assert policy.denies_any([PUBLIC, ipaddress.ip_address("10.0.0.1")])
    assert policy.denies_any([ipaddress.ip_address("fe80::1"), PUBLIC])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("::ffff:10.0.0.1", "10.0.0.1"),
        ("2002:a00:1::1", "10.0.0.1"),
        ("64:ff9b::a00:1", "10.0.0.1"),
        ("::a00:1", "10.0.0.1"),
        ("2001:0:4136:e378:8000:63bf:3fff:fdd2", "192.0.2.45"),  # Teredo 的客户端，RFC 4380 的例子
        ("2001:db8::1", None),
    ],
)
def test_embedded_ipv4(text: str, expected: str | None) -> None:
    inner = embedded_ipv4(ipaddress.IPv6Address(text))
    assert inner == (ipaddress.IPv4Address(expected) if expected is not None else None)
