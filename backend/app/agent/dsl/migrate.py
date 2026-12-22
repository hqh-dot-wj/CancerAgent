"""dsl_version 的升级链（docs/design/agent-v1.md 第 2.1、12.5 节）。

旧草稿和旧快照里的图读出来以后，先经这里升到当前版本，再交给 Graph 解析。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from app.agent.dsl.graph import DSL_VERSION

Upgrade = Callable[[dict[str, Any]], dict[str, Any]]

# 键是升级前的版本，函数把图从这个版本升一级。v1 是第一个版本，还没有升级步骤
_UPGRADES: Mapping[int, Upgrade] = MappingProxyType({})


class UnsupportedDslVersionError(ValueError):
    """dsl_version 不认识：不是整数，或者没有从它升到当前版本的路径（比如比当前的新）。"""

    def __init__(self, version: object) -> None:
        super().__init__(f"不支持的 DSL 版本：{version!r}")
        self.version = version


def migrate_graph(raw: Mapping[str, Any]) -> dict[str, Any]:
    """把图升到当前版本，v1 只做恒等升级。返回浅拷贝；升级步骤不要原地改传入的嵌套值。"""
    version = raw.get("dsl_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise UnsupportedDslVersionError(version)
    if not 1 <= version <= DSL_VERSION:
        raise UnsupportedDslVersionError(version)
    data = dict(raw)
    for current in range(version, DSL_VERSION):
        data = _UPGRADES[current](data)
        data["dsl_version"] = current + 1
    return data
