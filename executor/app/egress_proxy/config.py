"""沙箱出口代理的配置：从环境变量读，前缀 EGRESS_，只用标准库（docs/design/executor-v1.md 6.2）。

- SANDBOX_SOCKET、CONTROL_SOCKET：默认 /run/agent-egress/sandbox.sock、control.sock，
  和 executor 的 EXECUTOR_EGRESS_SANDBOX_SOCKET、EXECUTOR_EGRESS_CONTROL_SOCKET 一致；
- CONTROL_GROUP：control.sock 的属组，组名或 GID；空时不 chown；
- EXTRA_DENY_CIDRS：另外拒绝的网段，逗号分隔；
- TUNNELS_TOTAL：全局隧道上限，默认 256；
- LOG_LEVEL：DEBUG、INFO、WARNING、ERROR，默认 INFO；LOG_JSON：一行一个 JSON，默认 false。

没有放行内网段、放宽拒绝名单的开关：EXTRA_DENY_CIDRS 只能多拒。
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.egress_proxy.policy import IPNetwork
from app.egress_proxy.protocol import TUNNELS_TOTAL_DEFAULT

ENV_PREFIX = "EGRESS_"
DEFAULT_SANDBOX_SOCKET = "/run/agent-egress/sandbox.sock"
DEFAULT_CONTROL_SOCKET = "/run/agent-egress/control.sock"
SOCKET_PATH_MAX_BYTES = 107  # sun_path 是 108 字节，留一个给结尾的 NUL
TUNNELS_TOTAL_MAX = 65536
COUNT_PATTERN = re.compile(r"[0-9]{1,5}")
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR"})
TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
FALSE_WORDS = frozenset({"", "0", "false", "no", "off"})
GROUP_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,31}|[0-9]{1,10}")


class ConfigError(ValueError):
    """配置不合规；消息里写明是哪一项。"""


@dataclass(frozen=True, slots=True)
class ProxyConfig:
    sandbox_socket: str = DEFAULT_SANDBOX_SOCKET
    control_socket: str = DEFAULT_CONTROL_SOCKET
    control_group: str = ""
    extra_deny_cidrs: tuple[IPNetwork, ...] = ()
    tunnels_total: int = TUNNELS_TOTAL_DEFAULT
    log_level: str = "INFO"
    log_json: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> ProxyConfig:
        def read(name: str) -> str:
            return environ.get(f"{ENV_PREFIX}{name}", "").strip()

        config = cls(
            sandbox_socket=_socket_path(
                "SANDBOX_SOCKET", read("SANDBOX_SOCKET") or DEFAULT_SANDBOX_SOCKET
            ),
            control_socket=_socket_path(
                "CONTROL_SOCKET", read("CONTROL_SOCKET") or DEFAULT_CONTROL_SOCKET
            ),
            control_group=_group(read("CONTROL_GROUP")),
            extra_deny_cidrs=_cidrs(read("EXTRA_DENY_CIDRS")),
            tunnels_total=_tunnels_total(read("TUNNELS_TOTAL")),
            log_level=_log_level(read("LOG_LEVEL")),
            log_json=_flag("LOG_JSON", read("LOG_JSON")),
        )
        if config.sandbox_socket == config.control_socket:
            raise ConfigError("EGRESS_SANDBOX_SOCKET 和 EGRESS_CONTROL_SOCKET 不能是同一个路径")
        return config


def _socket_path(name: str, path: str) -> str:
    if not path.startswith("/") or "\x00" in path:
        raise ConfigError(f"{ENV_PREFIX}{name} 要是绝对路径")
    if len(path.encode()) > SOCKET_PATH_MAX_BYTES:
        raise ConfigError(f"{ENV_PREFIX}{name} 超过 {SOCKET_PATH_MAX_BYTES} 字节")
    return path


def _group(raw: str) -> str:
    if raw and not GROUP_PATTERN.fullmatch(raw):
        raise ConfigError(f"{ENV_PREFIX}CONTROL_GROUP 要是组名或 GID")
    return raw


def _cidrs(raw: str) -> tuple[IPNetwork, ...]:
    networks: list[IPNetwork] = []
    for item in raw.split(","):
        text = item.strip()
        if not text:
            continue
        try:
            networks.append(ipaddress.ip_network(text))
        except ValueError:
            raise ConfigError(
                f"{ENV_PREFIX}EXTRA_DENY_CIDRS 里的 {text!r} 不是合法的网段（主机位要为 0）"
            ) from None
    return tuple(networks)


def _tunnels_total(raw: str) -> int:
    if not raw:
        return TUNNELS_TOTAL_DEFAULT
    if not COUNT_PATTERN.fullmatch(raw) or not 1 <= int(raw) <= TUNNELS_TOTAL_MAX:
        raise ConfigError(f"{ENV_PREFIX}TUNNELS_TOTAL 要是 1–{TUNNELS_TOTAL_MAX} 的整数")
    return int(raw)


def _log_level(raw: str) -> str:
    level = raw.upper() or "INFO"
    if level not in LOG_LEVELS:
        raise ConfigError(f"{ENV_PREFIX}LOG_LEVEL 要是 {'、'.join(sorted(LOG_LEVELS))} 之一")
    return level


def _flag(name: str, raw: str) -> bool:
    word = raw.lower()
    if word in TRUE_WORDS:
        return True
    if word in FALSE_WORDS:
        return False
    raise ConfigError(f"{ENV_PREFIX}{name} 要是 true 或 false")
