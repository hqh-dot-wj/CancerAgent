"""执行请求的边界检查（docs/design/executor-v1.md 4.3）。

平台发来的请求也要查，不合格返回 422 EXECUTION_REQUEST_INVALID。错误说明里只写哪一项不对，
不回显源码、参数和密钥的值。比 4.3 多查的几项：
- entry 不超过 ENTRY_MAX_CHARS 个字符，并且是 NFKC 规范形式（Python 按 NFKC 规范标识符）；
- 只有函数工具能声明域名（第 0 节）：代码节点和分析带了 allowed_domains 也是 422；
- limits.timeout_ms 至少 1；memory_mb 为 0 时取最小的资源档；
- arguments_json、config_json 里的数要有限（1e400 会被解析成无穷大），字符串要能按 UTF-8 编码；
- 编码后的那一行请求不超过运行器读的上限（含换行）。
source、secrets 这些 string 字段不合法的 UTF-8 过不了 protobuf 的解析，是 400，到不了这里。
"""

from __future__ import annotations

import dataclasses
import ipaddress
import keyword
import re
import unicodedata
from collections.abc import Iterable, Mapping

from app.config import ExecutorSettings
from app.errors import ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.jsonsafe import finite_number, loads_strict, walk_problem
from app.plan import ExecutionPlan, encode_line, runner_request
from runner.protocol import (
    DEFAULT_ENTRY,
    KIND_ANALYZE,
    KIND_CODE,
    KIND_FUNCTION,
    OUTPUT_MAX_DEPTH,
    REQUEST_MAX_BYTES,
    RunnerKind,
    secret_name_allowed,
)

INVALID_CODE = "EXECUTION_REQUEST_INVALID"
UNPROCESSABLE = 422
SOURCE_MAX_KIB = 256
SOURCE_MAX_BYTES = SOURCE_MAX_KIB * 1024
ENTRY_MAX_CHARS = 128
JSON_MAX_DEPTH = OUTPUT_MAX_DEPTH  # 32 层
DOMAINS_MAX = 20
HOST_MAX_CHARS = 253
WILDCARD_PREFIX = "*."
MIN_DOMAIN_LABELS = 2  # 精确主机至少两级；通配后面也至少两级
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# M3.2 的代理变量会加进 env：声明了域名的执行给它们留出位置
EGRESS_ENV_RESERVE_BYTES = 1024

KINDS: dict[int, RunnerKind] = {
    executor_pb2.EXECUTION_KIND_CODE: KIND_CODE,
    executor_pb2.EXECUTION_KIND_FUNCTION: KIND_FUNCTION,
    executor_pb2.EXECUTION_KIND_ANALYZE: KIND_ANALYZE,
}
ISOLATIONS = frozenset({executor_pb2.ISOLATION_SANDBOX, executor_pb2.ISOLATION_MICROVM})


def invalid(detail: str) -> ExecutorError:
    return ExecutorError(
        status_code=UNPROCESSABLE, code=INVALID_CODE, title="执行请求不合规", detail=detail
    )


def _source(source: str) -> str:
    if not source:
        raise invalid("source 为空")
    if len(source.encode("utf-8")) > SOURCE_MAX_BYTES:
        raise invalid(f"source 超过 {SOURCE_MAX_KIB} KiB")
    return source


def _entry(entry: str) -> str:
    name = entry or DEFAULT_ENTRY
    well_formed = name.isidentifier() and not keyword.iskeyword(name)
    if not well_formed or len(name) > ENTRY_MAX_CHARS:
        raise invalid("entry 不是合法的 Python 标识符")
    if unicodedata.normalize("NFKC", name) != name:
        raise invalid("entry 不是 NFKC 规范形式")
    return name


def _json_object(raw: bytes, field_name: str) -> dict[str, object]:
    if not raw:
        return {}
    try:
        value = loads_strict(raw)
    except ValueError:
        raise invalid(f"{field_name} 不是合法的 JSON") from None
    if not isinstance(value, dict):
        raise invalid(f"{field_name} 不是对象")
    problem = walk_problem(value, max_depth=JSON_MAX_DEPTH, scalar=finite_number)
    if problem is not None:
        raise invalid(f"{field_name} {problem}")
    return value


def _secrets(secrets: Mapping[str, str]) -> dict[str, str]:
    for name, value in secrets.items():
        if not secret_name_allowed(name):
            raise invalid("secrets 里有不合规的名字")
        if "\x00" in value:
            raise invalid("secrets 的值里有 NUL")
    return dict(secrets)


def domain_allowed(domain: str) -> bool:
    """6.3：小写 punycode；精确主机或 *. 开头的一级通配；不能是 IP。"""
    host = domain.removeprefix(WILDCARD_PREFIX)
    labels = host.split(".")
    if len(host) > HOST_MAX_CHARS or len(labels) < MIN_DOMAIN_LABELS:
        return False
    if not all(DOMAIN_LABEL.fullmatch(label) for label in labels):
        return False
    if labels[-1].isdigit():
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


def _domains(domains: Iterable[str], kind: RunnerKind) -> tuple[str, ...]:
    picked = tuple(domains)
    if not picked:
        return ()
    if kind != KIND_FUNCTION:
        raise invalid("只有函数工具能声明 allowed_domains")
    if len(picked) > DOMAINS_MAX:
        raise invalid(f"allowed_domains 超过 {DOMAINS_MAX} 个")
    if not all(domain_allowed(domain) for domain in picked):
        raise invalid("allowed_domains 里有不合规的域名")
    return picked


def _limits(limits: executor_pb2.ExecutionLimits, settings: ExecutorSettings) -> tuple[int, int]:
    """返回超时和资源档。"""
    if not 1 <= limits.timeout_ms <= settings.max_timeout_ms:
        raise invalid(f"limits.timeout_ms 要在 1 到 {settings.max_timeout_ms} 之间")
    tiers = [tier for tier in settings.memory_tiers_mb if tier >= limits.memory_mb]
    if not tiers:
        raise invalid(f"limits.memory_mb 超过最大的资源档 {settings.largest_tier_mb}")
    return limits.timeout_ms, tiers[0]


def _with_line(plan: ExecutionPlan) -> ExecutionPlan:
    try:
        line = encode_line(runner_request(plan, env=plan.secrets))
    except (ValueError, UnicodeEncodeError):
        raise invalid("请求里有不能编码的值") from None
    reserve = EGRESS_ENV_RESERVE_BYTES if plan.allowed_domains else 0
    if len(line) + reserve > REQUEST_MAX_BYTES:
        raise invalid("请求编码后超过运行器读的上限")
    return dataclasses.replace(plan, line=line)


def validate_request(
    message: executor_pb2.ExecuteRequest, settings: ExecutorSettings
) -> ExecutionPlan:
    """4.3 的检查；不合格抛 422。返回的计划里带着编码好的那一行请求。"""
    kind = KINDS.get(message.kind)
    if kind is None:
        raise invalid("kind 不是已知的值")
    if message.isolation not in ISOLATIONS:
        raise invalid("isolation 不是已知的值")
    timeout_ms, tier_mb = _limits(message.limits, settings)
    plan = ExecutionPlan(
        request_id=message.request_id,
        run_id=message.run_id,
        kind=kind,
        isolation=message.isolation,
        entry=_entry(message.entry),
        allowed_domains=_domains(message.allowed_domains, kind),
        timeout_ms=timeout_ms,
        tier_mb=tier_mb,
        source=_source(message.source),
        arguments=_json_object(message.arguments_json, "arguments_json"),
        config=_json_object(message.config_json, "config_json"),
        secrets=_secrets(message.secrets),
    )
    return _with_line(plan)
