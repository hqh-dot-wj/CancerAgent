"""出网白名单（docs/design/toolhub-v1.md 第 2.5、5.3、9.2 节「白名单」）。

- 主机：小写、国际化域名转 punycode（common.normalize_host）。*.example.com 只匹配一级子域，
  通配符后面至少两级（*.com 不行），不能接 IP；精确主机可以是 IP 字面量（内网目标）；
- 端口：不填时按协议取 443 或 80；PATCH 显式传 null 也是改回按协议取。端口要在 TOOLHUB_ALLOWED_PORTS
  里（5.2），不然规则永远匹配不上，录入时就报错；
- 路径前缀：以 / 开头。先把非保留字符的百分号编码解开、其余的转成大写，再按 RFC 3986 消掉
  「.」「..」段；拒绝 %2F、%5C、反斜杠、空段（//）、?、#；非 ASCII 字符编码成 UTF-8 的百分号形式；
- 新建在咨询锁里查 500 条的上限；协议、主机、端口、路径前缀都相同的规则只能有一条（409）。

不合规的 400 EGRESS_RULE_INVALID。审计记在规则上（toolhub.egress_rule.create、.update、.delete），
outbox 是 toolhub.egress_rule.changed。normalize_rule_host、normalize_path 是纯函数，执行侧匹配
请求地址时按同一套规则规范化路径，两边才对得上。
"""

from __future__ import annotations

import ipaddress
import re
import string
from typing import Any
from urllib.parse import quote

from app.core.etag import assert_if_match
from app.core.utils import new_prefixed_id, utcnow
from app.toolhub.admin.context import (
    AdminContext,
    AuditTarget,
    create_once,
    record_change,
    rejections_audited,
    toolhub_event,
    touch,
)
from app.toolhub.enums import EgressScheme
from app.toolhub.errors import egress_rule_invalid, egress_rule_limit, egress_rule_not_found
from app.toolhub.schemas.common import DEFAULT_PORTS, normalize_host, row_etag
from app.toolhub.schemas.egress import EgressRuleCreateIn, EgressRuleOut, EgressRuleUpdateIn
from app.toolhub.tables import (
    EGRESS_RULE_ID_PREFIX,
    EGRESS_RULES_MAX,
    HOST_MAX_LENGTH,
    PATH_PREFIX_MAX_LENGTH,
    EgressRuleTable,
)

__all__ = [
    "EGRESS_RULE_CHANGED_TOPIC",
    "WILDCARD_PREFIX",
    "canonical_path",
    "create_rule",
    "delete_rule",
    "list_all_rules",
    "normalize_path",
    "normalize_rule_host",
    "rule_out",
    "update_rule",
]

EGRESS_RULE_CHANGED_TOPIC = "toolhub.egress_rule.changed"
CREATE_ACTION = "toolhub.egress_rule.create"
UPDATE_ACTION = "toolhub.egress_rule.update"
DELETE_ACTION = "toolhub.egress_rule.delete"
RULE_TABLE = "egress_rule"
WILDCARD_PREFIX = "*."
PORT_FIELD = "port"
NOTE_FIELD = "note"

_HEX_BASE = 16
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")
# 路径里原样保留的字符：非保留字符、子分隔符、「:」「@」、分段的「/」和已校验过的百分号编码
_PATH_SAFE = "-._~!$&'()*+,;=:@/%"
_ESCAPE = re.compile(r"%([0-9A-Fa-f]{2})")
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_SLASH_ESCAPE = re.compile(r"%(2f|5c)", re.IGNORECASE)
_REJECTED_PATH_CHARS = frozenset("\\?#")
_DOT_SEGMENTS = frozenset({".", ".."})


# ---------------------------------------------------------------- 规范化（纯函数）


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def normalize_rule_host(raw: str) -> str:
    """规则的主机：精确主机或 *.example.com。不合规时抛 ValueError（说明里不带取值）。"""
    host = raw.strip()
    if not host.startswith(WILDCARD_PREFIX):
        return normalize_host(host)
    base = normalize_host(host.removeprefix(WILDCARD_PREFIX))
    if _is_ip(base) or "." not in base:
        raise ValueError("通配符后面至少要有两级域名，而且不能是 IP")
    wildcard = WILDCARD_PREFIX + base
    if len(wildcard) > HOST_MAX_LENGTH:
        raise ValueError(f"主机名超过 {HOST_MAX_LENGTH} 个字符")
    return wildcard


def _normalize_escape(match: re.Match[str]) -> str:
    """非保留字符的百分号编码解开，其余的十六进制转成大写。"""
    hexdigits = match.group(1)
    char = chr(int(hexdigits, _HEX_BASE))
    return char if char in _UNRESERVED else f"%{hexdigits.upper()}"


def _remove_dot_segments(path: str) -> str:
    """RFC 3986 5.2.4，只处理以 / 开头的路径；「..」到了根就停在根上。"""
    segments = path.split("/")[1:]
    kept: list[str] = []
    for segment in segments:
        if segment == "..":
            if kept:
                kept.pop()
        elif segment != ".":
            kept.append(segment)
    result = "/" + "/".join(kept)
    if segments[-1] in _DOT_SEGMENTS and not result.endswith("/"):
        result += "/"
    return result


def _check_path_syntax(raw: str) -> None:
    if not raw.startswith("/"):
        raise ValueError("路径前缀要以 / 开头")
    if not raw.isprintable() or " " in raw or _REJECTED_PATH_CHARS.intersection(raw):
        raise ValueError("路径前缀不能有空白、控制字符、反斜杠、? 或 #")
    if _BAD_ESCAPE.search(raw) or _SLASH_ESCAPE.search(raw):
        raise ValueError("路径前缀的百分号编码不合法，或者编码了 / 或 \\")


def canonical_path(raw: str) -> str:
    """路径规范化（5.3），不限长度：请求的路径也用它（execution/egress_rules.py）。

    不合规时抛 ValueError。
    """
    _check_path_syntax(raw)
    decoded = _ESCAPE.sub(_normalize_escape, quote(raw, safe=_PATH_SAFE))
    if "//" in decoded:
        raise ValueError("路径前缀不能有空段（//）")
    return _remove_dot_segments(decoded)


def normalize_path(raw: str) -> str:
    """规则的路径前缀：规范化后不超过列宽。不合规时抛 ValueError。"""
    path = canonical_path(raw)
    if len(path) > PATH_PREFIX_MAX_LENGTH:
        raise ValueError(f"规范化后超过 {PATH_PREFIX_MAX_LENGTH} 个字符")
    return path


def _valid_host(raw: str) -> str:
    try:
        return normalize_rule_host(raw)
    except ValueError as exc:
        raise egress_rule_invalid(f"主机：{exc}") from exc


def _valid_path(raw: str) -> str:
    try:
        return normalize_path(raw)
    except ValueError as exc:
        raise egress_rule_invalid(f"路径前缀：{exc}") from exc


# ---------------------------------------------------------------- 接口


def _valid_port(port: int, allowed: frozenset[int]) -> int:
    if port not in allowed:
        ports = "、".join(str(item) for item in sorted(allowed))
        raise egress_rule_invalid(f"端口 {port} 不在允许的端口里（TOOLHUB_ALLOWED_PORTS：{ports}）")
    return port


def rule_out(row: EgressRuleTable) -> EgressRuleOut:
    return EgressRuleOut(
        id=row.id,
        scheme=EgressScheme(row.scheme),
        host=row.host,
        port=row.port,
        path_prefix=row.path_prefix,
        enabled=row.enabled,
        note=row.note,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        etag=row_etag(RULE_TABLE, row.id, row.version),
    )


def _target(row: EgressRuleTable) -> AuditTarget:
    return AuditTarget(RULE_TABLE, row.id, row.host)


def _content(row: EgressRuleTable) -> dict[str, Any]:
    return {
        "rule_id": row.id,
        "scheme": row.scheme,
        "host": row.host,
        "port": row.port,
        "path_prefix": row.path_prefix,
        "enabled": row.enabled,
        "note": row.note,
    }


async def list_all_rules(ctx: AdminContext) -> list[EgressRuleOut]:
    """全部规则，最多 500 条，不分页。"""
    return [rule_out(row) for row in await ctx.stores.egress.list_rules()]


def _new_rule(ctx: AdminContext, data: EgressRuleCreateIn) -> EgressRuleTable:
    now = utcnow()
    port = data.port if data.port is not None else DEFAULT_PORTS[data.scheme.value]
    return EgressRuleTable(
        id=new_prefixed_id(EGRESS_RULE_ID_PREFIX),
        scheme=data.scheme.value,
        host=_valid_host(data.host),
        port=_valid_port(port, ctx.settings.toolhub_allowed_port_set()),
        path_prefix=_valid_path(data.path_prefix),
        enabled=data.enabled,
        note=data.note,
        created_by=ctx.principal.user_id,
        version=1,
        created_at=now,
        updated_at=now,
    )


async def _create(ctx: AdminContext, data: EgressRuleCreateIn) -> EgressRuleOut:
    attempt = {"scheme": data.scheme.value, "host": data.host, "path_prefix": data.path_prefix}
    pending = toolhub_event(ctx, CREATE_ACTION, AuditTarget(RULE_TABLE, None, data.host), attempt)
    async with rejections_audited(ctx, pending):
        row = _new_rule(ctx, data)
        await ctx.stores.egress.lock_rules()
        if await ctx.stores.egress.count_rules() >= EGRESS_RULES_MAX:
            raise egress_rule_limit(EGRESS_RULES_MAX)
        await ctx.stores.egress.add_rule(row)
    event = toolhub_event(ctx, CREATE_ACTION, _target(row), _content(row))
    await record_change(ctx, event, topic=EGRESS_RULE_CHANGED_TOPIC, payload={"rule_id": row.id})
    return rule_out(row)


async def create_rule(
    ctx: AdminContext, data: EgressRuleCreateIn, idempotency_key: str | None
) -> EgressRuleOut:
    return await create_once(
        ctx,
        scope=CREATE_ACTION,
        key=idempotency_key,
        payload=data,
        create=lambda: _create(ctx, data),
        model=EgressRuleOut,
    )


def _wanted(
    row: EgressRuleTable, data: EgressRuleUpdateIn, allowed_ports: frozenset[int]
) -> dict[str, Any]:
    """修改后的各列。不传的不改；port 显式传 null 改回按（修改后的）协议取默认端口。

    端口变了才查允许的端口：配置收紧以后，只改备注、启停的不受影响。
    """
    scheme = data.scheme.value if data.scheme is not None else row.scheme
    port = row.port
    if PORT_FIELD in data.model_fields_set:
        port = data.port if data.port is not None else DEFAULT_PORTS[scheme]
    return {
        "scheme": scheme,
        "host": _valid_host(data.host) if data.host is not None else row.host,
        "port": port if port == row.port else _valid_port(port, allowed_ports),
        "path_prefix": (
            _valid_path(data.path_prefix) if data.path_prefix is not None else row.path_prefix
        ),
        "note": data.note if NOTE_FIELD in data.model_fields_set else row.note,
        "enabled": data.enabled if data.enabled is not None else row.enabled,
    }


def _apply(
    row: EgressRuleTable, data: EgressRuleUpdateIn, allowed_ports: frozenset[int]
) -> dict[str, dict[str, Any]]:
    wanted = _wanted(row, data, allowed_ports)
    changes: dict[str, dict[str, Any]] = {}
    for field, value in wanted.items():
        old = getattr(row, field)
        if value != old:
            changes[field] = {"old": old, "new": value}
            setattr(row, field, value)
    return changes


async def update_rule(
    ctx: AdminContext, rule_id: str, data: EgressRuleUpdateIn, *, if_match: str | None
) -> EgressRuleOut:
    """没有变化时不加 version、不记审计。"""
    row = await ctx.stores.egress.lock_rule(rule_id)
    if row is None:
        raise egress_rule_not_found()
    assert_if_match(if_match, rule_out(row).etag)
    attempt = toolhub_event(ctx, UPDATE_ACTION, _target(row), {"rule": _content(row)})
    async with rejections_audited(ctx, attempt):
        changes = _apply(row, data, ctx.settings.toolhub_allowed_port_set())
        if changes:
            touch(row)
            await ctx.stores.egress.save_rule(row)
    if not changes:
        return rule_out(row)
    event = toolhub_event(ctx, UPDATE_ACTION, _target(row), {"rule_id": row.id, "changes": changes})
    await record_change(ctx, event, topic=EGRESS_RULE_CHANGED_TOPIC, payload={"rule_id": row.id})
    return rule_out(row)


async def delete_rule(ctx: AdminContext, rule_id: str) -> None:
    """用到这个地址的 HTTP 请求节点运行时会失败；确认弹窗由前端给。"""
    row = await ctx.stores.egress.lock_rule(rule_id)
    if row is None:
        raise egress_rule_not_found()
    await ctx.stores.egress.delete_rule(row)
    event = toolhub_event(ctx, DELETE_ACTION, _target(row), _content(row))
    await record_change(ctx, event, topic=EGRESS_RULE_CHANGED_TOPIC, payload={"rule_id": row.id})
