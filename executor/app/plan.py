"""校验过的一次执行，以及交给运行器的那一行请求（5.4）。

请求是一行 JSON，以 \\n 结尾，紧凑、保留非 ASCII（UTF-8），不超过 REQUEST_MAX_BYTES（含换行）。
limits 的后三项是 executor 的固定值，按 runner.protocol 的常量填，不由平台传。
- env：密钥；声明了域名的执行再加代理变量（6.1），令牌在代理变量里；
- redact：脱敏名单，这次的全部密钥值和出网令牌（第 7 节）；
- egress：声明了域名的执行为真，运行器起 127.0.0.1:3128 的转发。
令牌只随 stdin 上的这一行进沙箱，不进容器的创建参数。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.egress_proxy.protocol import PROXY_USER, SANDBOX_PROXY_HOST, SANDBOX_PROXY_PORT
from app.jsonsafe import dumps_compact
from runner.protocol import (
    OUTPUT_MAX_BYTES,
    PROTOCOL_VERSION,
    STREAM_PREVIEW_BYTES,
    STREAM_TOTAL_MAX_BYTES,
    RunnerKind,
    RunnerRequest,
)

LINE_END = b"\n"
PROXY_VARIABLES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
NO_PROXY_VARIABLES = ("NO_PROXY", "no_proxy")


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    """validation.py 的产物。源码、参数、配置、密钥都不进 repr，免得被日志带出去。"""

    request_id: str
    run_id: str
    kind: RunnerKind
    isolation: int  # executor_pb2.Isolation 的值
    entry: str
    allowed_domains: tuple[str, ...]
    timeout_ms: int
    tier_mb: int  # 不小于请求的内存的最小资源档
    source: str = field(repr=False)
    arguments: dict[str, object] = field(repr=False)
    config: dict[str, object] = field(repr=False)
    secrets: dict[str, str] = field(repr=False)
    # 交给运行器的那一行。声明了域名的执行这里还没有令牌，执行时按 request_line(plan, 令牌) 重编
    line: bytes = field(default=b"", repr=False)

    @property
    def egress(self) -> bool:
        return bool(self.allowed_domains)


def proxy_env(token: str) -> dict[str, str]:
    """代理变量（6.1）：大小写两套都指向沙箱里的转发，令牌是用户名 exec 的密码；NO_PROXY 置空。"""
    url = f"http://{PROXY_USER}:{token}@{SANDBOX_PROXY_HOST}:{SANDBOX_PROXY_PORT}"
    return {
        **dict.fromkeys(PROXY_VARIABLES, url),
        **dict.fromkeys(NO_PROXY_VARIABLES, ""),
    }


def runner_request(
    plan: ExecutionPlan, *, env: Mapping[str, str], redact: Sequence[str]
) -> RunnerRequest:
    return {
        "v": PROTOCOL_VERSION,
        "kind": plan.kind,
        "source": plan.source,
        "entry": plan.entry,
        "arguments": plan.arguments,
        "config": plan.config,
        "idempotency_key": plan.request_id,
        "env": dict(env),
        "limits": {
            "timeout_ms": plan.timeout_ms,
            "memory_mb": plan.tier_mb,
            "output_bytes": OUTPUT_MAX_BYTES,
            "stream_bytes": STREAM_PREVIEW_BYTES,
            "stream_total_bytes": STREAM_TOTAL_MAX_BYTES,
        },
        "redact": list(redact),
        "egress": plan.egress,
    }


def encode_line(request: RunnerRequest) -> bytes:
    """一行 JSON 加换行。值里有 NaN 时抛 ValueError，有孤立代理项时抛 UnicodeEncodeError。"""
    return dumps_compact(request) + LINE_END


def request_line(plan: ExecutionPlan, token: str | None = None) -> bytes:
    """交给运行器的那一行：env 是密钥，给了令牌时再加代理变量；redact 是密钥值，再加令牌。"""
    env = dict(plan.secrets)
    redact = list(plan.secrets.values())
    if token is not None:
        env.update(proxy_env(token))
        redact.append(token)
    return encode_line(runner_request(plan, env=env, redact=redact))
