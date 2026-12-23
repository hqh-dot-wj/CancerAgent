"""权限摘要和变化转成响应（docs/design/store-v1.md 3.6）。摘要是清单规则算出来的那份驼峰 JSON。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.toolhub.packages.rules import is_expanded, permission_changes
from app.toolhub.schemas.package_permissions import (
    PermissionActionOut,
    PermissionChangeOut,
    PermissionDiffOut,
    PermissionLimitsOut,
    PermissionSummaryOut,
)


def permissions_out(summary: Mapping[str, Any]) -> PermissionSummaryOut:
    limits = summary["limits"]
    return PermissionSummaryOut(
        network=list(summary["network"]),
        subprocess=summary["subprocess"],
        limits=PermissionLimitsOut(
            timeout_seconds=limits["timeoutSeconds"], memory_mb=limits["memoryMb"]
        ),
        actions=[
            PermissionActionOut(name=item["name"], side_effect=item["sideEffect"])
            for item in summary["actions"]
        ],
        secrets=list(summary["secrets"]),
        runtime=list(summary["runtime"]),
    )


def permission_diff(
    base_version: str, old: Mapping[str, Any], new: Mapping[str, Any]
) -> PermissionDiffOut:
    """new 和当前版本 old 比。"""
    changes = permission_changes(dict(old), dict(new))
    return PermissionDiffOut(
        base_version=base_version,
        expanded=is_expanded(changes),
        changes=[PermissionChangeOut.model_validate(item) for item in changes],
    )
