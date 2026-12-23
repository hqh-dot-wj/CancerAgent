"""第八项，许可证（docs/design/store-v1.md 4.6）：按 SPDX 解析，不在许可名单里的给警告。

OR 是任选其一，有一个在名单里就行；AND 要全部在。WITH 后面的例外只会放宽条件，按前面的许可证算。
LicenseRef-… 是 SPDX 允许的自定义许可证，能解析，但一定不在名单里，由审核员看。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Collection
from typing import Any

from license_expression import (
    OR,
    ExpressionError,
    LicenseWithExceptionSymbol,
    get_spdx_licensing,
)

from app.checker.base import CheckContext, Checker
from app.checker.contracts import Finding
from app.checker.findings import make_finding
from app.enums import FindingLevel

_CUSTOM = re.compile(r"(?:DocumentRef-[A-Za-z0-9.-]+:)?LicenseRef-[A-Za-z0-9.-]+")


def _allowed(node: Any, allowlist: Collection[str]) -> bool:
    if isinstance(node, LicenseWithExceptionSymbol):
        node = node.license_symbol
    if node.isliteral:
        return node.key in allowlist
    choices = [_allowed(child, allowlist) for child in node.args]
    return any(choices) if isinstance(node, OR) else all(choices)


def inspect(expression: str, allowlist: Collection[str]) -> list[Finding]:
    licensing = get_spdx_licensing()
    try:
        parsed = licensing.parse(expression)
        unknown = licensing.unknown_license_keys(expression)
    except ExpressionError:
        parsed, unknown = None, []
    unknown = [key for key in unknown if not _CUSTOM.fullmatch(key)]
    if parsed is None or unknown:
        detail = f"，不认识 {'、'.join(unknown)}" if unknown else ""
        message = f"「{expression}」不是合法的 SPDX 许可证表达式{detail}"
        return [_finding("license-invalid", FindingLevel.ERROR, message)]
    if _allowed(parsed, allowlist):
        return []
    message = f"许可证 {expression} 不在许可名单里"
    return [_finding("license-not-listed", FindingLevel.WARNING, message)]


def _finding(rule: str, level: FindingLevel, message: str) -> Finding:
    return make_finding(rule, level, message, file="manifest.json")


async def check(ctx: CheckContext) -> list[Finding]:
    expression = str(ctx.package.facts.manifest["license"])
    return await asyncio.to_thread(inspect, expression, ctx.settings.license_allow_set())


CHECKER = Checker(name="license", version="1", check=check)
