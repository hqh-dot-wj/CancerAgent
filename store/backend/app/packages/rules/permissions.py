"""风险等级与权限摘要（docs/design/store-v1.md 3.6）。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from .portable import is_secret_item

RISKS = ("L0", "L1", "L2", "L3")
TIMEOUT_SECONDS_DEFAULT = 30
MEMORY_MB_DEFAULT = 256
_L3_NETWORK_MIN = 11  # 超过 10 项


def permission_summary(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """合规的清单对应的权限摘要，清单里省略的项补上默认值。

    依赖原样写进去，不规范化：两边装的 packaging 版本不同，规范化的结果可能不一样。
    """
    permissions = manifest.get("permissions", {})
    limits = permissions.get("limits", {})
    network = sorted(permissions.get("network", []))
    subprocess = permissions.get("subprocess", False)
    actions = [
        {"name": item["name"], "sideEffect": item.get("sideEffect", True)}
        for item in _actions(manifest)
    ]
    return {
        "type": manifest["type"],
        "risk": risk_level(
            network=len(network),
            subprocess=subprocess,
            side_effect=any(action["sideEffect"] for action in actions),
        ),
        "network": network,
        "subprocess": subprocess,
        # JSON Schema 的整数包括 30.0，转成 int 才能保证摘要值相同
        "limits": {
            "timeoutSeconds": int(limits.get("timeoutSeconds", TIMEOUT_SECONDS_DEFAULT)),
            "memoryMb": int(limits.get("memoryMb", MEMORY_MB_DEFAULT)),
        },
        "actions": sorted(actions, key=lambda action: str(action["name"])),
        "secrets": sorted(
            name
            for name, item in manifest.get("config", {}).get("properties", {}).items()
            if is_secret_item(item)
        ),
        "runtime": sorted(manifest["runtime"].get("requires", [])),
    }


def risk_level(*, network: int, subprocess: bool, side_effect: bool) -> str:
    """满足多条时取最高的。network 是域名的个数。"""
    if subprocess or network >= _L3_NETWORK_MIN:
        return "L3"
    if side_effect:
        return "L2"
    return "L1" if network else "L0"


def permissions_digest(summary: dict[str, Any]) -> str:
    """权限摘要值：规范化的 JSON 取 SHA-256，小写十六进制。"""
    text = json.dumps(summary, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _actions(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    """函数包的操作，或者技能包的脚本。"""
    if manifest["type"] == "function":
        return list(manifest["operations"])
    return list(manifest["skill"].get("scripts", []))
