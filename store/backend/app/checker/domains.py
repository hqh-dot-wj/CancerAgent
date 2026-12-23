"""从文字里找域名，和清单里 permissions.network 的写法比对（docs/design/store-v1.md 4.6）。"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Collection, Iterator

from app.checker.patterns import compile_text

# 带协议的，或者 www. 开头的。中文标点紧跟在网址后面时不算主机名的一部分
_URL = compile_text(
    r"\b(?:(?:https?|wss?|ftp)://|(?=www\.))"
    r"([^\s/?#\"'<>\\`()\[\]{}，。、；：！？（）【】《》「」“”]{1,300})"
)
# 「见https://docs.example.com里的说明」：域名后面紧跟着的汉字
_TRAILING_TEXT = re.compile(r"(?<=[a-z0-9])[^\x00-\x7f][^.]*$")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"(?:{_LABEL}\.)+[A-Za-z][A-Za-z0-9-]{{0,61}}[A-Za-z0-9]")
_BARE = re.compile(rf"((?:{_LABEL}\.)+([A-Za-z]{{2,24}}))(?::[0-9]{{1,5}})?(?:/\S*)?")
_BARE_MAX_CHARS = 300
_WILDCARD = "*."
# 没有写协议的字符串，只认常见的顶级域名：main.py、report.md 的结尾也是国家域名，不能都算
_COMMON_TLDS = frozenset(
    {"ai", "app", "art", "asia", "biz", "cc", "club", "cloud", "cn", "co", "com", "dev", "edu"}
    | {"eu", "fun", "gov", "hk", "info", "ink", "io", "jp", "kr", "link", "live", "ltd", "me"}
    | {"net", "online", "org", "pro", "ru", "sg", "shop", "site", "space", "store", "tech"}
    | {"top", "tv", "tw", "uk", "us", "vip", "wang", "work", "xyz"}
)


def _host(authority: str) -> str | None:
    """去掉用户名和端口，转成小写的 punycode；本机地址和不完整的不算。"""
    name = authority.rpartition("@")[2].partition(":")[0].rstrip(".").lower()
    name = _TRAILING_TEXT.sub("", name)
    try:
        name = name if name.isascii() else name.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if _is_ip(name):
        return None if ipaddress.ip_address(name).is_loopback else name
    return name if _HOST.fullmatch(name) else None


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def url_hosts(text: str) -> Iterator[tuple[str, int]]:
    """网址里的主机：(主机, 在文字里的位置)。"""
    for match in _URL.finditer(text):
        host = _host(match[1])
        if host is not None:
            yield host, match.start()


def bare_host(text: str) -> str | None:
    """整段文字就是一个主机名（可以带端口和路径），如 "api.example.com"。"""
    if len(text) > _BARE_MAX_CHARS:
        return None
    match = _BARE.fullmatch(text)
    if match is None or match[2].lower() not in _COMMON_TLDS:
        return None
    return _host(match[1])


def is_declared(host: str, network: Collection[str]) -> bool:
    """通配只匹配一级：*.example.com 包含 a.example.com，不包含 a.b.example.com。"""
    parent = host.partition(".")[2]
    return host in network or f"{_WILDCARD}{parent}" in network
