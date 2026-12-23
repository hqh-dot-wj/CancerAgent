"""工具中心的设置（docs/design/toolhub-v1.md 第 3–5 节），由 app/core/config.py 的 Settings 继承。

仓库的设置（TOOLHUB_STORE_*，store-v1.md 6.1）也在这里。

不单独实例化：环境变量文件、大小写等加载方式由 Settings 定。地址规则（5.2）：只放行 https，
目标 IP 全在内网放行网段里时才允许 http；端口要在 TOOLHUB_ALLOWED_PORTS 里。
"""

from __future__ import annotations

import ipaddress
from typing import Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings

__all__ = ["ToolhubSettings"]

_KIB = 1024
_MIB = 1024 * 1024
_DAY_SECONDS = 86400
_PORT_MIN = 1
_PORT_MAX = 65535
# TOOLHUB_PRIVATE_CIDRS 不能碰的网段：「本网络」0.0.0.0/8（连 0.0.0.0 等于连本机）、环回、
# 链路本地（含云元数据 169.254.169.254）、IPv6 的未指定和环回地址、IPv4 映射的 IPv6
_FORBIDDEN_V4 = ("0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16")
_FORBIDDEN_V6 = ("::/128", "::1/128", "fe80::/10", "::ffff:0:0/96")
_TOOLHUB_FORBIDDEN_NETWORKS = tuple(map(ipaddress.ip_network, _FORBIDDEN_V4 + _FORBIDDEN_V6))
_CGNAT_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")


def _csv_items(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _is_private_only(net: ipaddress.IPv4Network | ipaddress.IPv6Network) -> bool:
    """整个网段都在内网（私有地址，或运营商级 NAT 的 100.64.0.0/10），且不碰上面的危险网段。"""
    if net.is_multicast or net.is_reserved:
        return False
    if any(net.version == bad.version and net.overlaps(bad) for bad in _TOOLHUB_FORBIDDEN_NETWORKS):
        return False
    if isinstance(net, ipaddress.IPv4Network) and net.subnet_of(_CGNAT_NETWORK):
        return True
    return net.is_private


class ToolhubSettings(BaseSettings):
    """工具中心的设置项。"""

    toolhub_private_cidrs: str = Field(default="", description="允许访问的内网网段（逗号分隔）")
    toolhub_allowed_ports: str = Field(default="443", description="允许访问的端口（逗号分隔）")
    toolhub_ca_bundle: str | None = Field(default=None, description="私有 CA 证书文件路径")
    toolhub_connection_test_timeout_seconds: int = Field(
        default=15, ge=1, le=120, description="连接测试的整体超时（秒）"
    )
    toolhub_mcp_connect_timeout_seconds: float = Field(
        default=5.0, gt=0, le=60, description="MCP 客户端的建连超时（秒）"
    )
    toolhub_mcp_write_timeout_seconds: float = Field(
        default=10.0, gt=0, le=120, description="MCP 客户端的写超时（秒）"
    )
    toolhub_mcp_pool_timeout_seconds: float = Field(
        default=5.0, gt=0, le=60, description="MCP 客户端等空闲连接的超时（秒）"
    )
    toolhub_mcp_max_response_bytes: int = Field(
        default=8 * _MIB, ge=64 * _KIB, le=64 * _MIB, description="MCP 单个响应体的上限"
    )
    toolhub_mcp_max_sse_event_bytes: int = Field(
        default=4 * _MIB, ge=64 * _KIB, le=64 * _MIB, description="MCP 的 SSE 单个事件的上限"
    )
    toolhub_result_max_text_chars: int = Field(
        default=100_000, ge=1000, le=1_000_000, description="工具结果交给模型的文本上限（字符）"
    )
    toolhub_result_max_data_bytes: int = Field(
        default=_MIB, ge=_KIB, le=16 * _MIB, description="工具结构化结果序列化后的上限"
    )
    toolhub_http_max_request_bytes: int = Field(
        default=_MIB, ge=_KIB, le=16 * _MIB, description="HTTP 请求节点的请求体上限"
    )
    toolhub_http_max_response_bytes: int = Field(
        default=_MIB, ge=_KIB, le=16 * _MIB, description="HTTP 请求节点的响应体上限"
    )
    # 同步（3.4）：间隔按服务的 ttlMs 取，夹在上下限之间并加抖动；失败时翻倍，最长到上限
    toolhub_sync_default_interval_seconds: int = Field(
        default=3600, ge=60, le=_DAY_SECONDS, description="服务没给 ttlMs 时的同步间隔（秒）"
    )
    toolhub_sync_min_interval_seconds: int = Field(
        default=1800, ge=60, le=_DAY_SECONDS, description="同步间隔的下限（秒）"
    )
    toolhub_sync_max_interval_seconds: int = Field(
        default=_DAY_SECONDS, ge=60, le=7 * _DAY_SECONDS, description="同步间隔和退避的上限（秒）"
    )
    toolhub_sync_jitter_ratio: float = Field(
        default=0.1, ge=0, le=0.5, description="同步间隔的随机抖动比例（±）"
    )
    toolhub_resync_cooldown_seconds: int = Field(
        default=300, ge=10, le=_DAY_SECONDS, description="调用触发的同步，同一工具的最短间隔（秒）"
    )

    # 仓库（store-v1.md 6.1）：关着时仓库的接口返回 404，同步任务直接返回
    toolhub_store_enabled: bool = Field(default=False, description="启用工具与技能仓库")
    toolhub_store_metadata_url: str | None = Field(
        default=None, description="签名元数据的地址，如 https://dl.store.example.com/metadata/"
    )
    toolhub_store_targets_url: str | None = Field(
        default=None, description="目标文件的地址，如 https://dl.store.example.com/targets/"
    )
    toolhub_store_root_file: str | None = Field(
        default=None, description="初始 root.json 的路径，随部署下发"
    )
    toolhub_store_sync_minutes: int = Field(
        default=10, ge=1, le=60, description="同步周期（分钟），也是吊销最晚生效的时间"
    )
    toolhub_store_stale_alert_hours: int = Field(
        default=24, ge=1, le=720, description="连续这么久同步不成功就报警（小时）"
    )
    toolhub_store_allowed_publishers: str = Field(
        default="", description="只允许安装这些发布者的包（逗号分隔），空表示不限"
    )
    toolhub_store_min_age_hours: int = Field(
        default=0, ge=0, le=720, description="新版本发布满这么多小时才能安装或升级"
    )
    toolhub_store_web_url: str | None = Field(
        default=None, description="仓库页面的地址，包详情页上「在仓库查看」用"
    )
    toolhub_package_versions_kept: int = Field(
        default=5, ge=1, le=50, description="每个包保留的已安装版本数，含当前版本"
    )

    @field_validator(
        "toolhub_ca_bundle",
        "toolhub_store_metadata_url",
        "toolhub_store_targets_url",
        "toolhub_store_root_file",
        "toolhub_store_web_url",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_toolhub(self) -> Self:
        """网段、端口能解析；同步间隔的上下限有序；SSE 单个事件不超过整个响应。"""
        _ = (self.toolhub_private_cidr_list(), self.toolhub_allowed_port_set())
        if not (
            self.toolhub_sync_min_interval_seconds
            <= self.toolhub_sync_default_interval_seconds
            <= self.toolhub_sync_max_interval_seconds
        ):
            raise ValueError(
                "TOOLHUB_SYNC_DEFAULT_INTERVAL_SECONDS 要在 TOOLHUB_SYNC_MIN_INTERVAL_SECONDS "
                "和 TOOLHUB_SYNC_MAX_INTERVAL_SECONDS 之间"
            )
        if self.toolhub_mcp_max_sse_event_bytes > self.toolhub_mcp_max_response_bytes:
            raise ValueError(
                "TOOLHUB_MCP_MAX_SSE_EVENT_BYTES 不能大于 TOOLHUB_MCP_MAX_RESPONSE_BYTES"
            )
        self._validate_store()
        return self

    def _validate_store(self) -> None:
        """启用仓库时，两个地址和初始的 root 文件都要配上。"""
        required = {
            "TOOLHUB_STORE_METADATA_URL": self.toolhub_store_metadata_url,
            "TOOLHUB_STORE_TARGETS_URL": self.toolhub_store_targets_url,
            "TOOLHUB_STORE_ROOT_FILE": self.toolhub_store_root_file,
        }
        missing = [name for name, value in required.items() if value is None]
        if self.toolhub_store_enabled and missing:
            raise ValueError(f"TOOLHUB_STORE_ENABLED=true 时必须配置 {'、'.join(missing)}")

    def toolhub_store_publisher_set(self) -> frozenset[str]:
        """允许安装的发布者；空集合表示不限。"""
        return frozenset(_csv_items(self.toolhub_store_allowed_publishers))

    def toolhub_private_cidr_list(self) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """TOOLHUB_PRIVATE_CIDRS 解析成网段（5.2）：只能是内网网段，比 SELF_HOSTED_ALLOWED_CIDRS
        严，0.0.0.0/0 这类含公网的、和环回或链路本地重叠的、组播和保留网段都拒绝。"""
        networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for item in _csv_items(self.toolhub_private_cidrs):
            try:
                net = ipaddress.ip_network(item, strict=False)
            except ValueError as exc:
                raise ValueError(f"TOOLHUB_PRIVATE_CIDRS 包含非法网段: {item}") from exc
            if not _is_private_only(net):
                raise ValueError(
                    f"TOOLHUB_PRIVATE_CIDRS 只能是内网网段，不能含环回、链路本地和保留网段: {item}"
                )
            networks.append(net)
        return networks

    def toolhub_allowed_port_set(self) -> frozenset[int]:
        """TOOLHUB_ALLOWED_PORTS 解析成端口集合：至少一个，每个在 1–65535。"""
        ports: set[int] = set()
        for item in _csv_items(self.toolhub_allowed_ports):
            if not (item.isascii() and item.isdigit()) or not _PORT_MIN <= int(item) <= _PORT_MAX:
                raise ValueError(f"TOOLHUB_ALLOWED_PORTS 包含非法端口: {item}")
            ports.add(int(item))
        if not ports:
            raise ValueError("TOOLHUB_ALLOWED_PORTS 至少要有一个端口")
        return frozenset(ports)
