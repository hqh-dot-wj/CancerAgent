"""SemVer 2.0 的比较（docs/design/store-v1.md 3.2）。清单的 version 不带构建信息。

不用 packaging：它按 PEP 440 解析，1.2.0-rc.1 这类写法的规则不一样。
"""

from __future__ import annotations

from collections.abc import Iterable

# 包看到的平台版本，清单的 platform 按它检查。和部署时可以改的 APP_VERSION 分开：包依赖的是 ctx、
# 运行环境、技能函数这些约定，约定变了才改它
PLATFORM_VERSION = "1.0.0"

type VersionKey = tuple[tuple[int, ...], int, tuple[tuple[int, int, str], ...]]

_PRERELEASE = 0
_RELEASE = 1
_NUMERIC = 0
_ALPHANUMERIC = 1


def _identifier_key(item: str) -> tuple[int, int, str]:
    """数字标识按数值比，低于字母标识；字母标识按 ASCII 比。"""
    return (_NUMERIC, int(item), "") if item.isdigit() else (_ALPHANUMERIC, 0, item)


def version_key(version: str) -> VersionKey:
    """排序键：主、次、修订号，正式版高于同号的预发布版，预发布标识逐段比，段数多的更高。"""
    core, _, label = version.partition("-")
    numbers = tuple(int(part) for part in core.split("."))
    identifiers = tuple(_identifier_key(item) for item in label.split(".")) if label else ()
    return numbers, _PRERELEASE if label else _RELEASE, identifiers


def is_prerelease(version: str) -> bool:
    return "-" in version


def is_newer(candidate: str, current: str) -> bool:
    return version_key(candidate) > version_key(current)


def newest_first(versions: Iterable[str]) -> list[str]:
    return sorted(versions, key=version_key, reverse=True)
