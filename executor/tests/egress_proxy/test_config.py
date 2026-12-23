"""代理的配置：环境变量 EGRESS_*，默认值和 executor 的 socket 路径一致。纯函数。"""

from __future__ import annotations

import ipaddress

import pytest

from app.config import ExecutorSettings
from app.egress_proxy.config import ConfigError, ProxyConfig
from app.egress_proxy.protocol import TUNNELS_TOTAL_DEFAULT


def test_defaults_match_the_executor_settings() -> None:
    config = ProxyConfig.from_env({})
    executor = ExecutorSettings(_env_file=None)
    assert config.sandbox_socket == executor.egress_sandbox_socket
    assert config.control_socket == executor.egress_control_socket
    assert config.control_group == ""
    assert config.extra_deny_cidrs == ()
    assert config.tunnels_total == TUNNELS_TOTAL_DEFAULT
    assert (config.log_level, config.log_json) == ("INFO", False)


def test_values_from_the_environment() -> None:
    config = ProxyConfig.from_env(
        {
            "EGRESS_SANDBOX_SOCKET": "/srv/egress/s.sock",
            "EGRESS_CONTROL_SOCKET": "/srv/egress/c.sock",
            "EGRESS_CONTROL_GROUP": "executor",
            "EGRESS_EXTRA_DENY_CIDRS": " 203.0.113.0/28, 2001:db8:1::/48 ,198.51.100.7,",
            "EGRESS_TUNNELS_TOTAL": "32",
            "EGRESS_LOG_LEVEL": "debug",
            "EGRESS_LOG_JSON": "true",
        }
    )
    assert (config.sandbox_socket, config.control_socket) == (
        "/srv/egress/s.sock",
        "/srv/egress/c.sock",
    )
    assert config.control_group == "executor"
    assert config.extra_deny_cidrs == (
        ipaddress.ip_network("203.0.113.0/28"),
        ipaddress.ip_network("2001:db8:1::/48"),
        ipaddress.ip_network("198.51.100.7/32"),
    )
    assert config.tunnels_total == 32
    assert (config.log_level, config.log_json) == ("DEBUG", True)


def test_group_may_be_a_gid() -> None:
    assert ProxyConfig.from_env({"EGRESS_CONTROL_GROUP": "1001"}).control_group == "1001"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("EGRESS_EXTRA_DENY_CIDRS", "203.0.113.5/24"),  # 主机位不为 0，多半是写错了
        ("EGRESS_EXTRA_DENY_CIDRS", "not-a-network"),
        ("EGRESS_TUNNELS_TOTAL", "0"),
        ("EGRESS_TUNNELS_TOTAL", "65537"),
        ("EGRESS_TUNNELS_TOTAL", "-1"),
        ("EGRESS_TUNNELS_TOTAL", "1" * 5000),
        ("EGRESS_LOG_LEVEL", "TRACE"),
        ("EGRESS_LOG_JSON", "maybe"),
        ("EGRESS_SANDBOX_SOCKET", "relative/sandbox.sock"),
        ("EGRESS_CONTROL_SOCKET", "/run/" + "x" * 120 + ".sock"),
        ("EGRESS_CONTROL_SOCKET", "/run/agent-egress/sandbox.sock"),  # 和沙箱 socket 重了
        ("EGRESS_CONTROL_GROUP", "bad group"),
    ],
)
def test_invalid_values_are_rejected(name: str, value: str) -> None:
    with pytest.raises(ConfigError) as caught:
        ProxyConfig.from_env({name: value})
    assert "EGRESS_" in str(caught.value)


def test_there_is_no_switch_to_allow_private_networks() -> None:
    """拒绝名单只能多拒：没有任何放行内网、放宽规则的配置项。"""
    fields = set(ProxyConfig.__dataclass_fields__)
    assert fields == {
        "sandbox_socket",
        "control_socket",
        "control_group",
        "extra_deny_cidrs",
        "tunnels_total",
        "log_level",
        "log_json",
    }
