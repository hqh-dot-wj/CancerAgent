"""两个版本的权限变化（docs/api/agentpkg/README.md「权限摘要与变化」）。"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

ADDED = "added"
REMOVED = "removed"
CHANGED = "changed"


@dataclass(frozen=True, slots=True)
class PermissionChange:
    kind: str
    change: str
    name: str | None
    before: Any
    after: Any
    expanded: bool


def permission_changes(old: dict[str, Any], new: dict[str, Any]) -> tuple[PermissionChange, ...]:
    """两份权限摘要的差别，没变的不列。先按类别、再按名字排，同名时去掉的在前。"""
    limits = (old["limits"], new["limits"])
    return (
        *_value("risk", old["risk"], new["risk"]),
        *_names("network", old["network"], new["network"], grows=True),
        *_value("subprocess", old["subprocess"], new["subprocess"]),
        *_value("timeout", *(item["timeoutSeconds"] for item in limits)),
        *_value("memory", *(item["memoryMb"] for item in limits)),
        *_actions(_side_effects(old), _side_effects(new)),
        *_names("secret", old["secrets"], new["secrets"]),
        *_names("runtime", old["runtime"], new["runtime"]),
    )


def is_expanded(changes: Sequence[PermissionChange]) -> bool:
    """有一项扩大，就是权限扩大。"""
    return any(change.expanded for change in changes)


def _value(kind: str, before: Any, after: Any) -> Iterator[PermissionChange]:
    """单个值：等级、布尔和数值都是变大算扩大（L0 < L3，false < true）。"""
    if before != after:
        yield PermissionChange(kind, CHANGED, None, before, after, expanded=after > before)


def _names(
    kind: str, old: Sequence[str], new: Sequence[str], *, grows: bool = False
) -> Iterator[PermissionChange]:
    """一组名字，只有增减。grows 为真时，多出来的算扩大。"""
    for name in sorted({*old, *new}):
        if name not in new:
            yield PermissionChange(kind, REMOVED, name, None, None, expanded=False)
        elif name not in old:
            yield PermissionChange(kind, ADDED, name, None, None, expanded=grows)


def _actions(old: Mapping[str, bool], new: Mapping[str, bool]) -> Iterator[PermissionChange]:
    """操作或脚本：新增的有副作用，或者由无变成有，算扩大。"""
    for name in sorted({*old, *new}):
        before, after = old.get(name), new.get(name)
        if before == after:
            continue
        change = ADDED if before is None else REMOVED if after is None else CHANGED
        yield PermissionChange("action", change, name, before, after, expanded=bool(after))


def _side_effects(summary: Mapping[str, Any]) -> dict[str, bool]:
    return {action["name"]: action["sideEffect"] for action in summary["actions"]}
