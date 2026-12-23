"""清单的 runtime 能不能由 executor 的运行环境满足（docs/design/store-v1.md 7.2 第 2 步、8.3）。
纯函数。

- base 是运行环境的名字；requires 每一条都要预装着，版本也在范围里（装的是预发布版也算数）；
- 判断办法和仓库上传检查时一样（store/backend/app/checker/checks/runtime.py）：附加依赖
  （extras）装没装齐由审核的人核对，这里不拦；
- 写法由包规则查过。这里仍然读不懂的、带地址或环境标记的，按不满足算：宁可装不上，也不要
  装上以后跑不了。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from app.toolhub.packages.ports import RuntimeEnvironment

__all__ = ["unmet_requirements"]


def _unmet(text: str, runtime: RuntimeEnvironment) -> str | None:
    """满足时为空，否则是给人看的原因。"""
    try:
        wanted = Requirement(text)
    except InvalidRequirement:
        return f"「{text}」的写法不认识"
    if wanted.url is not None or wanted.marker is not None:
        return f"「{text}」不能带地址和环境标记"
    installed = runtime.distributions.get(canonicalize_name(wanted.name))
    if installed is None:
        return f"没有 {wanted.name}"
    try:
        fits = wanted.specifier.contains(Version(installed), prereleases=True)
    except InvalidVersion:
        fits = False
    return None if fits else f"{wanted.name} 是 {installed}，不满足「{text}」"


def _all_unmet(requires: Sequence[str], runtime: RuntimeEnvironment) -> list[str]:
    return [reason for text in requires if (reason := _unmet(text, runtime)) is not None]


def unmet_requirements(
    runtime: Mapping[str, Any], environments: Sequence[RuntimeEnvironment]
) -> list[str]:
    """返回不满足的原因，都满足时是空的。

    runtime 是清单里的 {base, requires}。仓库目录里只有 requires：没有 base 时，有一个运行环境
    都满足就算过，都不满足时说的是第一个环境缺什么。
    """
    base = runtime.get("base")
    candidates = [item for item in environments if base is None or item.name == base]
    if not candidates:
        return [f"没有运行环境 {base}" if base is not None else "没有可用的运行环境"]
    requires = runtime.get("requires", [])
    results = [_all_unmet(requires, item) for item in candidates]
    return [] if [] in results else results[0]
