"""函数工具的 allowed_domains（docs/design/executor-v1.md 6.3、10.4）。纯函数，不解析域名。

判定规则和沙箱出口代理登记授权时的一样，照抄 executor/app/egress_proxy/policy.py 的
pattern_allowed（backend 不 import executor，那边改了这里跟着改）：
- 每级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾；总长不超过 253；末尾不带点；
- 精确主机至少两级；*. 通配后面也至少两级；
- 不能是 IP：带冒号或方括号的、能按 IP 解析的、最后一级是纯数字或以 0x 开头的都算。

否则这样的域名能发布，调用时登记失败，结果是「执行服务暂时不可用」。

PUT 草稿时先规范化（去掉首尾空白、转小写、国际化域名转 punycode、去掉末尾的一个点）再判定，
存规范化以后的写法；发布时库里的草稿原样判定：版本原样复制草稿，executor 拿到的就是这一份。
"""

from __future__ import annotations

import ipaddress
import re

import idna

__all__ = ["WILDCARD_PREFIX", "checked_domain", "domain_problem", "normalize_domain"]

# 这几个常量同 executor/app/egress_proxy/policy.py
DOMAIN_MAX_CHARS = 253
DOMAIN_LABELS_MIN = 2
WILDCARD_PREFIX = "*."
HEX_PREFIX = "0x"
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

_IP = "不能是 IP，要写域名"
_IP_LIKE = "最后一级不能是纯数字或以 0x 开头，会被当成 IP"
_LABELS = "每一级 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"
_TOO_LONG = f"最长 {DOMAIN_MAX_CHARS} 个字符（不算 *.）"
_TOO_SHORT = "至少两级，如 example.com"
_WILDCARD_TOO_SHORT = "*. 后面至少两级，如 *.example.com"


def _ip_problem(host: str) -> str | None:
    """同 policy.is_ip_literal（先判能不能按 IP 解析，只为说明更准，结论一样）。"""
    if ":" in host or host.startswith("["):
        return _IP
    try:
        ipaddress.ip_address(host)
    except ValueError:
        last = host.rsplit(".", 1)[-1]
        return _IP_LIKE if last.isdigit() or last.startswith(HEX_PREFIX) else None
    return _IP


def domain_problem(pattern: str) -> str | None:
    """同 policy.pattern_allowed：不合规时返回说明（给人看），合规时返回 None。不做规范化。"""
    host = pattern.removeprefix(WILDCARD_PREFIX)
    problem = _ip_problem(host)
    if problem is not None:
        return problem
    if len(host) > DOMAIN_MAX_CHARS:
        return _TOO_LONG
    labels = host.split(".")
    if not all(DOMAIN_LABEL.fullmatch(label) for label in labels):
        return _LABELS
    if len(labels) < DOMAIN_LABELS_MIN:
        return _WILDCARD_TOO_SHORT if pattern.startswith(WILDCARD_PREFIX) else _TOO_SHORT
    return None


def _canonical(raw: str) -> str:
    """去掉首尾空白、转小写、去掉末尾的一个点；国际化域名转 punycode。"""
    text = raw.strip().lower().removesuffix(".")
    if text.isascii():
        return text
    host = text.removeprefix(WILDCARD_PREFIX)
    try:
        encoded = idna.encode(host).decode("ascii")
    except (idna.IDNAError, UnicodeError) as exc:
        raise ValueError("国际化域名不合法") from exc
    return f"{WILDCARD_PREFIX}{encoded}" if text.startswith(WILDCARD_PREFIX) else encoded


def checked_domain(raw: str, *, normalize: bool) -> str:
    """一项的写法：normalize 时先规范化（PUT），否则原样判定（发布时库里的草稿）。

    不合规时抛 ValueError，说明给人看。
    """
    domain = _canonical(raw) if normalize else raw
    problem = domain_problem(domain)
    if problem is not None:
        raise ValueError(problem)
    return domain


def normalize_domain(raw: str) -> str:
    """PUT 草稿时用：规范化以后按出口代理的规则判定。"""
    return checked_domain(raw, normalize=True)
