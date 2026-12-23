"""主机名规范化、域名匹配和地址拒绝名单（docs/design/executor-v1.md 6.2、6.3）。

都是纯函数，不解析域名、不连网。代理建隧道前按这里判定：
- 主机名只认 ASCII（客户端库会先转成 punycode），转小写、去掉末尾的一个点再比；
- IP 字面量直接拒绝。最后一段是纯数字、或者以 0x 开头的也按 IP 处理：有的库会把
  2130706433、0x7f000001 这类写法解析成 IP；
- 域名要和授权里的某一项完全相同，或者匹配 *.example.com 这样的一级通配：
  a.example.com 算，a.b.example.com 和 example.com 都不算；
- 解析出的每个地址都过拒绝名单（AddressPolicy），有一个落在名单里就整个拒绝。
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
type IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

HOST_MAX_CHARS = 253
MIN_LABELS = 2  # 精确主机至少两级；通配后面也至少两级（6.3）
WILDCARD_PREFIX = "*."
HEX_PREFIX = "0x"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
IPV4_MASK = 0xFFFFFFFF  # IPv6 地址的低 32 位

# 不论「是不是公网」都拒绝的网段（6.2）。文档地址、基准测试段等由 is_global 那一条兜住
DENY_CIDRS = (
    # IPv4
    "0.0.0.0/8",  # 未指定、「本网络」：连 0.0.0.0 等于连本机
    "10.0.0.0/8",  # RFC 1918
    "100.64.0.0/10",  # CGNAT，含阿里云的元数据地址 100.100.100.200
    "127.0.0.0/8",  # 环回
    "169.254.0.0/16",  # 链路本地，含云元数据地址 169.254.169.254
    "172.16.0.0/12",  # RFC 1918
    "192.168.0.0/16",  # RFC 1918
    "224.0.0.0/4",  # 组播
    "240.0.0.0/4",  # 保留
    "255.255.255.255/32",  # 广播
    # IPv6
    "::/8",  # IETF 保留：未指定、环回、IPv4 兼容地址 ::/96 都在里面
    "::ffff:0:0/96",  # IPv4 映射
    "64:ff9b::/96",  # NAT64
    "64:ff9b:1::/48",  # 本地用的 NAT64
    "2001::/32",  # Teredo
    "2002::/16",  # 6to4
    "fc00::/7",  # ULA，含 AWS 的 IPv6 元数据地址 fd00:ec2::254
    "fe80::/10",  # 链路本地
    "ff00::/8",  # 组播
)
DENY_NETWORKS: tuple[IPNetwork, ...] = tuple(ipaddress.ip_network(cidr) for cidr in DENY_CIDRS)
# 低 32 位就是内嵌 IPv4 的两种写法：NAT64 的 /96、已废弃的 IPv4 兼容地址
LOW_BITS_IPV4 = (ipaddress.IPv6Network("64:ff9b::/96"), ipaddress.IPv6Network("::/96"))


# ---------------------------------------------------------------- 主机名与域名


def normalize_host(raw: str) -> str | None:
    """转小写、去掉末尾的一个点。不是 ASCII 的返回 None（代理回 400）。"""
    if not raw.isascii():
        return None
    return raw.lower().removesuffix(".")


def is_ip_literal(host: str) -> bool:
    """规范化以后的主机名是不是 IP 写法：带冒号或方括号的、能按 IP 解析的、
    最后一段是纯数字或以 0x 开头的。"""
    if ":" in host or host.startswith("["):
        return True
    last = host.rsplit(".", 1)[-1]
    if last.isdigit() or last.startswith(HEX_PREFIX):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def host_well_formed(host: str) -> bool:
    """规范化以后的主机名：至少两级，每级 1–63 个小写字母、数字或连字符，不以连字符开头结尾。"""
    labels = host.split(".")
    if len(host) > HOST_MAX_CHARS or len(labels) < MIN_LABELS:
        return False
    return all(LABEL.fullmatch(label) for label in labels)


def pattern_allowed(pattern: str) -> bool:
    """登记授权时的域名（6.3）：精确主机，或 *. 加至少两级的一级通配；不能是 IP。"""
    host = pattern.removeprefix(WILDCARD_PREFIX)
    return host_well_formed(host) and not is_ip_literal(host)


def domain_matches(host: str, patterns: Iterable[str]) -> bool:
    """host 已规范化。和某一项完全相同，或者正好比 *.example.com 的后缀多一级。"""
    return any(_matches(host, pattern) for pattern in patterns)


def _matches(host: str, pattern: str) -> bool:
    if not pattern.startswith(WILDCARD_PREFIX):
        return host == pattern
    suffix = pattern.removeprefix("*")  # ".example.com"
    label = host.removesuffix(suffix)
    return host.endswith(suffix) and bool(label) and "." not in label


# ---------------------------------------------------------------- 地址


def is_global(address: IPAddress) -> bool:
    """默认的「是不是公网」。不是全局地址的一律拒绝：文档地址、基准测试段等都在这一条里。"""
    return address.is_global


def embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """IPv6 地址里内嵌的 IPv4：IPv4 映射、6to4、Teredo 的客户端、NAT64 的 /96、IPv4 兼容地址。"""
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    if any(address in network for network in LOW_BITS_IPV4):
        return ipaddress.IPv4Address(int(address) & IPV4_MASK)
    return None


def _listed(address: IPAddress, networks: Iterable[IPNetwork]) -> bool:
    return any(address in network for network in networks)


@dataclass(frozen=True, slots=True)
class AddressPolicy:
    """判定解析出的地址能不能连。

    生产用默认值：固定的拒绝名单、EGRESS_EXTRA_DENY_CIDRS、再加「不是全局地址的都拒绝」。
    is_public 只是构造参数，测试用它把某一个文档地址当作公网，覆盖「放行」的分支；
    没有任何能从环境变量或配置放行内网、放宽规则的开关。
    """

    extra_deny: tuple[IPNetwork, ...] = ()
    is_public: Callable[[IPAddress], bool] = is_global

    def denies(self, address: IPAddress) -> bool:
        if _listed(address, DENY_NETWORKS) or _listed(address, self.extra_deny):
            return True
        # 内嵌的 IPv4 再查一遍。现在的名单已经整段拒绝了这几类前缀，这里是双保险：
        # 以后改名单时，内嵌的内网地址也漏不过去
        if isinstance(address, ipaddress.IPv6Address):
            inner = embedded_ipv4(address)
            if inner is not None and self.denies(inner):
                return True
        return not self.is_public(address)

    def denies_any(self, addresses: Iterable[IPAddress]) -> bool:
        """有一个落在名单里就整个拒绝（防 DNS 重绑定：解析一次，之后只连校验过的地址）。"""
        return any(self.denies(address) for address in addresses)
