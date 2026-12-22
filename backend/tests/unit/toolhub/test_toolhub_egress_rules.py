"""出口的地址规则（5.2）和 HTTP 请求节点的白名单匹配（5.3）：execution/egress.py、egress_rules.py。

路径规范化和白名单接口存规则时用同一个函数（admin/egress_service.py 的 normalize_path），
这里逐条核对两边一致；主机比较用规则的存法（小写、punycode、IPv6 不带方括号）。
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from app.core.config import Settings
from app.toolhub.admin.egress_service import normalize_path, normalize_rule_host
from app.toolhub.execution import egress
from app.toolhub.execution.egress import (
    REASON_DNS,
    REASON_HOST,
    REASON_IP,
    REASON_PORT,
    REASON_SCHEME,
    REASON_URL,
    TargetChecker,
    TargetNotAllowedError,
    checked_ips,
    require_private,
    split_target,
    static_check,
)
from app.toolhub.execution.egress_rules import (
    candidate_hosts,
    fixed_part,
    host_matches,
    matching_rule,
    normalize_request_path,
    path_matches,
    prefix_covered,
)
from app.toolhub.execution.rows import EgressRuleRow
from tests.helpers.toolhub_execution_fakes import PUBLIC_IP, ManualClock

pytestmark = pytest.mark.unit

LONG_SEGMENT = 300  # 超过规则列宽 255


@pytest.fixture
def private_settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(
        update={"toolhub_allowed_ports": "443,80,8443", "toolhub_private_cidrs": "10.0.0.0/8"}
    )


# ---------------------------------------------------------------- 路径


@pytest.mark.parametrize(
    "raw",
    [
        "/",
        "/v1",
        "/v1/",
        "/v1/./a/../b",
        "/v1/..",
        "/v1/%7euser",
        "/v1/%2a%3A",
        "/v1/中文",
        "/v1/a%20b",
        "/a/b/c/../../..",
        "/../../etc",
    ],
)
def test_request_paths_normalise_like_rules(raw: str) -> None:
    assert normalize_request_path(raw) == normalize_path(raw)


def test_empty_request_path_is_root() -> None:
    assert normalize_request_path("") == "/"


def test_request_paths_are_not_held_to_the_rule_column() -> None:
    long = "/v1/" + "a" * LONG_SEGMENT
    assert normalize_request_path(long) == long
    with pytest.raises(ValueError):
        normalize_path(long)


@pytest.mark.parametrize(
    ("url", "fixed", "complete"),
    [
        ("https://h/v1/{{#a.b#}}", "https://h/v1/", False),
        ("https://h/v1{{#a.b#}}/x", "https://h/v1", False),
        ("https://h/v1?q={{#a.b#}}", "https://h/v1?q=", True),
        ("https://h/v1", "https://h/v1", True),
        ("https://h/v1?q=1", "https://h/v1?q=1", True),
    ],
)
def test_fixed_part(url: str, fixed: str, complete: bool) -> None:
    assert fixed_part(url) == (fixed, complete)


@pytest.mark.parametrize(
    "raw",
    ["/v1%2Fadmin", "/v1%5cadmin", "/v1\\admin", "/v1//admin", "/v1/%zz", "/v1/%2", "v1"],
)
def test_bad_request_paths(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_request_path(raw)


@pytest.mark.parametrize(
    ("path", "prefix", "expected"),
    [
        ("/v1", "/v1", True),
        ("/v1/users", "/v1", True),
        ("/v10", "/v1", False),
        ("/v1/", "/v1/", True),
        ("/v1/x", "/v1/", True),
        ("/v1", "/v1/", False),
        ("/anything", "/", True),
    ],
)
def test_path_matches_on_segment_boundary(path: str, prefix: str, expected: bool) -> None:
    assert path_matches(path, prefix) is expected


@pytest.mark.parametrize(
    ("fixed", "prefix", "complete", "expected"),
    [
        ("/v1/", "/v1", False, True),
        ("/v1/us", "/v1", False, True),
        ("/v1", "/v1", False, False),
        ("/v", "/v1", False, False),
        ("/v1", "/v1", True, True),
        ("/v10", "/v1", True, False),
        ("/v1/x", "/v1/", False, True),
    ],
)
def test_prefix_covered(fixed: str, prefix: str, complete: bool, expected: bool) -> None:
    assert prefix_covered(fixed, prefix, complete=complete) is expected


# ---------------------------------------------------------------- 主机


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("api.example.com", ("api.example.com", "*.example.com")),
        ("a.b.c.d", ("a.b.c.d", "*.b.c.d")),
        ("example.com", ("example.com",)),
        ("10.0.0.1", ("10.0.0.1",)),
        ("::1", ("::1",)),
    ],
)
def test_candidate_hosts(host: str, expected: tuple[str, ...]) -> None:
    assert candidate_hosts(host) == expected


@pytest.mark.parametrize(
    ("host", "pattern", "expected"),
    [
        ("api.example.com", "*.example.com", True),
        ("example.com", "*.example.com", False),
        ("a.b.example.com", "*.example.com", False),
        ("api.example.com", "api.example.com", True),
        ("10.0.0.1", "*.0.0.1", False),
    ],
)
def test_host_matches(host: str, pattern: str, expected: bool) -> None:
    assert host_matches(host, pattern) is expected


@pytest.mark.parametrize(
    "url",
    ["https://API.Example.COM./x", "https://例子.测试/x", "https://[2001:DB8::1]/x"],
)
def test_request_hosts_are_compared_in_rule_form(url: str, private_settings: Settings) -> None:
    _, _, host, _ = split_target(url)
    raw = url.split("//", 1)[1].split("/", 1)[0]

    assert host == normalize_rule_host(raw)


def test_matching_rule_needs_scheme_port_host_and_path() -> None:
    rules = [
        EgressRuleRow("r1", "https", "api.example.com", 443, "/v1"),
        EgressRuleRow("r2", "https", "*.example.com", 443, "/"),
    ]

    assert matching_rule(rules, ("https", "api.example.com", 443), "/v1/x") == rules[0]
    assert matching_rule(rules, ("https", "api.example.com", 443), "/v2") == rules[1]
    assert matching_rule(rules, ("http", "api.example.com", 443), "/v1") is None
    assert matching_rule(rules, ("https", "api.example.com", 8443), "/v1") is None
    assert matching_rule(rules, ("https", "example.com", 443), "/v1") is None


# ---------------------------------------------------------------- 写法、静态规则


def test_split_target() -> None:
    assert split_target("https://例子.测试:8443/x?y=1") == (
        "https://xn--fsqu00a.xn--0zwm56d:8443",
        "https",
        "xn--fsqu00a.xn--0zwm56d",
        8443,
    )
    assert split_target("http://[::1]/")[2:] == ("::1", 80)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/",
        "https://user:pw@example.com/",
        "https://example.com/#frag",
        "https://2130706433/",
        "https://0x7f000001/",
        "https://0177.0.0.1/",
        "https://127.1/",
        "https://exa mple.com/",
        "https:///nohost",
    ],
)
def test_bad_urls(url: str) -> None:
    with pytest.raises(TargetNotAllowedError) as caught:
        split_target(url)
    assert caught.value.reason == REASON_URL


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("https://example.com:8080/", REASON_PORT),
        ("https://localhost/", REASON_HOST),
        ("https://api.localhost/", REASON_HOST),
        ("https://metadata.google.internal/", REASON_HOST),
        ("https://169.254.169.254/", REASON_HOST),
    ],
)
def test_static_refusals(url: str, reason: str, test_settings: Settings) -> None:
    with pytest.raises(TargetNotAllowedError) as caught:
        static_check(url, test_settings)
    assert caught.value.reason == reason


# ---------------------------------------------------------------- IP


@pytest.mark.parametrize(
    "ip",
    ["127.0.0.1", "::1", "169.254.169.254", "::ffff:127.0.0.1", "0.1.2.3", "100.100.100.200"],
)
def test_forbidden_ips(ip: str, private_settings: Settings) -> None:
    with pytest.raises(TargetNotAllowedError) as caught:
        checked_ips("https://example.com:443", [ip], private_settings)
    assert caught.value.reason == REASON_IP
    assert ip not in str(caught.value)


def test_private_ips_need_explicit_cidr(
    test_settings: Settings, private_settings: Settings
) -> None:
    with pytest.raises(TargetNotAllowedError):
        checked_ips("https://example.com:443", ["10.1.2.3"], test_settings)
    with pytest.raises(TargetNotAllowedError):
        checked_ips("https://example.com:443", ["192.168.1.1"], private_settings)

    assert checked_ips("https://example.com:443", ["10.1.2.3"], private_settings) == ("10.1.2.3",)
    assert checked_ips("https://example.com:443", [PUBLIC_IP], test_settings) == (PUBLIC_IP,)


def test_plain_http_only_to_private_cidrs(private_settings: Settings) -> None:
    require_private(("10.1.2.3",), private_settings)
    with pytest.raises(TargetNotAllowedError) as caught:
        require_private((PUBLIC_IP,), private_settings)
    assert caught.value.reason == REASON_SCHEME
    with pytest.raises(TargetNotAllowedError):
        require_private(("10.1.2.3", PUBLIC_IP), private_settings)


# ---------------------------------------------------------------- 解析与缓存


class _Resolver:
    def __init__(self, table: dict[str, Sequence[str]]) -> None:
        self.table = table
        self.calls: list[str] = []

    async def __call__(self, host: str, _port: int) -> Sequence[str]:
        self.calls.append(host)
        if host not in self.table:
            raise OSError("NXDOMAIN")
        return self.table[host]


async def test_checker_resolves_and_caches(test_settings: Settings) -> None:
    resolver = _Resolver({"api.example.com": [PUBLIC_IP]})
    clock = ManualClock()
    checker = TargetChecker(resolver=resolver, clock=clock)

    first = await checker.check("https://api.example.com/x", test_settings)
    await checker.check("https://api.example.com/y", test_settings)

    assert first.resolved_ips == (PUBLIC_IP,)
    assert first.origin == "https://api.example.com:443"
    assert resolver.calls == ["api.example.com"]
    clock.advance(egress.RESOLVE_CACHE_SECONDS + 1)
    await checker.check("https://api.example.com/z", test_settings)
    assert resolver.calls == ["api.example.com", "api.example.com"]


async def test_cached_ips_are_rechecked_against_current_settings(
    private_settings: Settings, test_settings: Settings
) -> None:
    resolver = _Resolver({"intranet.example.com": ["10.1.2.3"]})
    checker = TargetChecker(resolver=resolver)

    await checker.check("https://intranet.example.com/", private_settings)
    with pytest.raises(TargetNotAllowedError) as caught:
        await checker.check("https://intranet.example.com/", test_settings)

    assert caught.value.reason == REASON_IP
    assert len(resolver.calls) == 1


async def test_resolution_failures_are_refused_and_not_cached(test_settings: Settings) -> None:
    resolver = _Resolver({"empty.example.com": []})
    checker = TargetChecker(resolver=resolver)

    for url in ("https://nowhere.example.com/", "https://empty.example.com/"):
        with pytest.raises(TargetNotAllowedError) as caught:
            await checker.check(url, test_settings)
        assert caught.value.reason == REASON_DNS
    with pytest.raises(TargetNotAllowedError):
        await checker.check("https://nowhere.example.com/", test_settings)

    assert resolver.calls.count("nowhere.example.com") == 2


async def test_dns_rebinding_to_loopback_is_refused(test_settings: Settings) -> None:
    checker = TargetChecker(resolver=_Resolver({"rebind.example.com": [PUBLIC_IP, "127.0.0.1"]}))

    with pytest.raises(TargetNotAllowedError) as caught:
        await checker.check("https://rebind.example.com/", test_settings)

    assert caught.value.reason == REASON_IP


async def test_ip_literals_are_not_resolved(private_settings: Settings) -> None:
    resolver = _Resolver({})
    checker = TargetChecker(resolver=resolver)

    target = await checker.check("http://10.1.2.3/", private_settings)

    assert target.resolved_ips == ("10.1.2.3",)
    assert resolver.calls == []


async def test_plain_http_to_public_host_is_refused(private_settings: Settings) -> None:
    checker = TargetChecker(resolver=_Resolver({"api.example.com": [PUBLIC_IP]}))

    with pytest.raises(TargetNotAllowedError) as caught:
        await checker.check("http://api.example.com/", private_settings)

    assert caught.value.reason == REASON_SCHEME


async def test_cache_is_bounded(test_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(egress, "RESOLVE_CACHE_HOSTS", 2)
    hosts = {f"h{i}.example.com": [PUBLIC_IP] for i in range(3)}
    resolver = _Resolver(hosts)
    checker = TargetChecker(resolver=resolver)

    for host in hosts:
        await checker.check(f"https://{host}/", test_settings)
    await checker.check("https://h0.example.com/", test_settings)

    assert resolver.calls.count("h0.example.com") == 2
    checker.clear()
    await checker.check("https://h2.example.com/", test_settings)
    assert resolver.calls.count("h2.example.com") == 2
