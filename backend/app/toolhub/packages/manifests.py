"""从校验过的清单里取后台要用的几样，省略的项补上默认值（docs/design/store-v1.md 3.2、7.1）。
纯函数。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

__all__ = ["config_schema_of", "timeout_limit_ms"]

_TIMEOUT_SECONDS_DEFAULT = 30
_MS_PER_SECOND = 1000


def config_schema_of(manifest: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """配置项的 schema；清单没写 config 就是没有配置项。"""
    schema: Mapping[str, Any] = (manifest or {}).get("config", {})
    return schema


def timeout_limit_ms(manifest: Mapping[str, Any] | None) -> int:
    """工具超时的上限：清单的 limits.timeoutSeconds，管理员只能往下调。"""
    limits = (manifest or {}).get("permissions", {}).get("limits", {})
    return int(limits.get("timeoutSeconds", _TIMEOUT_SECONDS_DEFAULT)) * _MS_PER_SECOND
