"""出网域名（docs/design/executor-v1.md 6.3）。

判定照抄平台的 app/toolhub/admin/function_domains.py，平台的测试比对两边的结论。平台存函数工具的域名
前会先规范化；包的内容不能改，所以这里原样判定：大写、末尾的点、没转成 punycode 的都不收。
"""

from __future__ import annotations

import ipaddress
import re

DOMAIN_MAX_CHARS = 253
DOMAIN_LABELS_MIN = 2
WILDCARD_PREFIX = "*."
_HEX_PREFIX = "0x"
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def domain_problem(pattern: str) -> str | None:
    host = pattern.removeprefix(WILDCARD_PREFIX)
    if _is_ip_like(host):
        return "不能是 IP，最后一级也不能是纯数字或以 0x 开头"
    if len(host) > DOMAIN_MAX_CHARS:
        return f"最长 {DOMAIN_MAX_CHARS} 个字符（不算 *.）"
    labels = host.split(".")
    if not all(_LABEL.fullmatch(label) for label in labels):
        return "每一级是 1–63 个小写字母、数字或连字符，不以连字符开头或结尾"
    if len(labels) < DOMAIN_LABELS_MIN:
        return "至少两级，如 example.com、*.example.com"
    return None


def _is_ip_like(host: str) -> bool:
    if ":" in host or host.startswith("["):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        last = host.rsplit(".", 1)[-1]
        return last.isdigit() or last.startswith(_HEX_PREFIX)
    return True
