"""版本号的先后（docs/design/store-v1.md 3.2、4.5），按 SemVer 2.0 第 11 条比较。

packaging 只认 PEP 440 的预发布写法，比不了 1.2.0-rc.1 这样的版本号，所以自己写。格式在上传时已经
查过，这里不再查。
"""

from __future__ import annotations

from collections.abc import Iterable

type _Identifier = tuple[int, int, str]
type VersionKey = tuple[int, int, int, int, tuple[_Identifier, ...]]


def _identifier_key(identifier: str) -> _Identifier:
    """数字标识符按数值比，而且总是低于带字母的；带字母的按 ASCII 比。"""
    return (0, int(identifier), "") if identifier.isdecimal() else (1, 0, identifier)


def version_key(version: str) -> VersionKey:
    """排序键，版本低的在前。前几段都相同时，预发布标签段数多的高。"""
    core, _, prerelease = version.partition("-")
    major, minor, patch = (int(part) for part in core.split("."))
    if not prerelease:
        return major, minor, patch, 1, ()
    return major, minor, patch, 0, tuple(map(_identifier_key, prerelease.split(".")))


def highest_below(version: str, candidates: Iterable[str]) -> str | None:
    """candidates 里比 version 低的、最高的那个，没有时为空。"""
    ceiling = version_key(version)
    lower = [item for item in candidates if version_key(item) < ceiling]
    return max(lower, key=version_key, default=None)
