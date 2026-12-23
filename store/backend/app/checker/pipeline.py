"""依次跑八项检查，拼成报告（docs/design/store-v1.md 4.6）。

每一项各自接住异常和超时，记成 error，不影响后面的；error 不算通过，所以查不了的包放不过去。
结构没通过时后面的不跑，inspected 为空。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Mapping, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory

from app.checker.base import CheckContext, Checker
from app.checker.checks import CHECKS, structure
from app.checker.contracts import CheckerResult, CheckReport, Finding, InspectedOut
from app.checker.findings import CheckerError, Outcome, broken, conclude, make_finding
from app.checker.settings import CheckerSettings
from app.enums import CheckResult, FindingLevel
from app.ids import utcnow
from app.packages.rules import InspectedPackage, read_package_files

logger = logging.getLogger(__name__)


async def _guarded(
    name: str, checking: Awaitable[list[Finding]], settings: CheckerSettings
) -> Outcome:
    seconds = settings.checker_tool_timeout_seconds
    try:
        async with asyncio.timeout(seconds):
            return conclude(await checking)
    except TimeoutError:
        return broken("check-timeout", f"超过 {seconds} 秒没有跑完")
    except CheckerError as exc:
        return broken("check-error", str(exc))
    except Exception:
        logger.exception("检查器 %s 出错", name)
        return broken("check-error", "检查器内部出错")


async def _run(checker: Checker, ctx: CheckContext) -> CheckerResult:
    started_at = utcnow()
    if checker.tool is not None and checker.tool in ctx.settings.checker_skip_set():
        # 只有开发环境能跳过（settings 里拦了 prod）。给警告，一定会进人工审核
        note = make_finding("skipped", FindingLevel.WARNING, f"开发环境跳过：没有跑 {checker.tool}")
        outcome = Outcome(CheckResult.WARNING, [note])
    else:
        outcome = await _guarded(checker.name, checker.check(ctx), ctx.settings)
    return CheckerResult(
        checker=checker.name,
        checker_version=checker.version,
        result=outcome.result,
        findings=outcome.findings,
        started_at=started_at,
        finished_at=utcnow(),
    )


async def _check_structure(
    package: bytes, settings: CheckerSettings
) -> tuple[InspectedPackage | None, CheckerResult]:
    started_at = utcnow()
    inspected: InspectedPackage | None = None

    async def inspect() -> list[Finding]:
        nonlocal inspected
        inspected, findings = await asyncio.to_thread(structure.inspect, package)
        return findings

    outcome = await _guarded(structure.NAME, inspect(), settings)
    result = CheckerResult(
        checker=structure.NAME,
        checker_version=structure.VERSION,
        result=outcome.result,
        findings=outcome.findings,
        started_at=started_at,
        finished_at=utcnow(),
    )
    return inspected, result


def _unpack(files: Mapping[str, bytes], root: Path) -> None:
    """只写普通文件。路径 rules 已经查过，这里再确认一次没有写到外面。"""
    root.mkdir()
    base = root.resolve()
    for name, content in files.items():
        target = root.joinpath(*name.split("/"))
        if not target.resolve().is_relative_to(base):
            raise ValueError("包里的路径跑到了目录外面")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as file:
            file.write(content)


async def run_checks(
    package: bytes, settings: CheckerSettings, checks: Sequence[Checker] = CHECKS
) -> CheckReport:
    inspected, first = await _check_structure(package, settings)
    if inspected is None:
        return CheckReport(results=[first], inspected=None)
    files = await asyncio.to_thread(read_package_files, package)
    with TemporaryDirectory(prefix="check-", ignore_cleanup_errors=True) as scratch:
        ctx = CheckContext(inspected, files, Path(scratch), settings)
        await asyncio.to_thread(_unpack, files, ctx.root)
        results = [first, *[await _run(checker, ctx) for checker in checks]]
    facts = inspected.facts
    out = InspectedOut(
        manifest=facts.manifest,
        risk=facts.risk,
        permissions=facts.permissions,
        permissions_sha256=facts.permissions_sha256,
    )
    return CheckReport(results=results, inspected=out)
