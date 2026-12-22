"""HTTP 请求节点的白名单（docs/design/toolhub-v1.md 5.3、8.5，归 B2）。

- 路径规范化：和白名单接口存规则时同一套规则（admin/egress_service.py 的 canonical_path）：
  非保留字符的百分号编码解开、其余的转大写，非 ASCII 编码成 UTF-8，消掉 . 和 .. 段；拒绝 %2F、%5C、
  反斜杠、空段（//）、空白和控制字符。请求的空路径当作 /；规则列宽（255 个字符）只限规则，不限
  请求的路径。匹配用规范化后的路径，发出去的也是它，白名单看到的和服务收到的是同一个路径；
- 主机：规则里存的是 normalize_host 的写法（小写、punycode、IPv6 不带方括号），请求的主机由
  origin_of 经同一个函数规范化后再比；
- 规则：协议、端口相等；主机精确相等或 *.example.com 恰好一级子域；路径以 path_prefix 开头且在段
  边界上（/v1 匹配 /v1 和 /v1/…，不匹配 /v10；以 / 结尾的前缀按字面前缀比）。库里按
  (协议, 端口, 主机 ∈ {精确主机, 一级通配}) 取候选，再在这里逐条比；
- 发布时（8.5）拿到的是地址模板，只看第一个占位符之前写死的部分（fixed_part）：没有占位符、或
  已经写到 ? 的，路径是完整的，照常匹配；否则写死的路径要已经越过前缀的段边界，后面接什么都还在
  前缀里。
"""

from __future__ import annotations

from collections.abc import Sequence

from app.toolhub.admin.egress_service import canonical_path
from app.toolhub.execution.egress import is_ip_literal
from app.toolhub.execution.rows import EgressRuleRow

__all__ = [
    "PLACEHOLDER_OPEN",
    "candidate_hosts",
    "fixed_part",
    "host_matches",
    "matching_rule",
    "normalize_request_path",
    "path_matches",
    "prefix_covered",
]

PLACEHOLDER_OPEN = "{{#"  # 智能体 DSL 占位符的开头（agent-v1.md）

_WILDCARD = "*."
_ROOT = "/"
_QUERY = "?"


def fixed_part(url: str) -> tuple[str, bool]:
    """地址模板第一个占位符之前写死的部分，以及其中的路径是不是完整的（8.5）。"""
    fixed, placeholder, _ = url.partition(PLACEHOLDER_OPEN)
    return fixed, not placeholder or _QUERY in fixed


def normalize_request_path(raw: str) -> str:
    """请求地址的路径，规范化同规则的 path_prefix；空路径当作 /。不合规时抛 ValueError。"""
    return canonical_path(raw or _ROOT)


def path_matches(path: str, prefix: str) -> bool:
    """规范化后的路径在不在前缀里，按段边界比。"""
    if prefix.endswith(_ROOT):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + _ROOT)


def prefix_covered(fixed_path: str, prefix: str, *, complete: bool) -> bool:
    """发布时：写死的路径（规范化后）接上任何内容，都还在前缀里（8.5）。"""
    if complete:
        return path_matches(fixed_path, prefix)
    boundary = prefix if prefix.endswith(_ROOT) else prefix + _ROOT
    return fixed_path.startswith(boundary)


def candidate_hosts(host: str) -> tuple[str, ...]:
    """库里取候选规则用：精确主机，以及能匹配它的一级通配（*.后面至少两级）。"""
    if is_ip_literal(host):
        return (host,)
    parent = host.partition(".")[2]
    if parent.count(".") < 1:
        return (host,)
    return (host, _WILDCARD + parent)


def host_matches(host: str, pattern: str) -> bool:
    """规则的主机：精确相等，或 *.example.com 恰好一级子域（不含 example.com 本身）。"""
    if not pattern.startswith(_WILDCARD):
        return host == pattern
    label, _, parent = host.partition(".")
    return bool(label) and not is_ip_literal(host) and _WILDCARD + parent == pattern


def matching_rule(
    rules: Sequence[EgressRuleRow], target: tuple[str, str, int], path: str
) -> EgressRuleRow | None:
    """第一条协议、主机、端口、路径都对得上的规则；target 是 (scheme, host, port)。"""
    scheme, host, port = target
    for rule in rules:
        same_origin = rule.scheme == scheme and rule.port == port
        if same_origin and host_matches(host, rule.host) and path_matches(path, rule.path_prefix):
            return rule
    return None
