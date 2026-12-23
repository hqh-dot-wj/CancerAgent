"""一次检查的进程：python -m app.checker，制品从标准输入进来，CheckReport 的 JSON 从标准输出出去。

只要检查跑完了退出码就是 0，通没通过看报告；没有报告的都算没跑成（docs/design/store-v1.md 4.6）。
日志走标准错误。
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from app.checker.contracts import PACKAGE_MAX_BYTES
from app.checker.limits import apply_limits
from app.checker.pipeline import run_checks
from app.checker.settings import CheckerSettings

EXIT_TOO_LARGE = 2


async def _check(package: bytes, settings: CheckerSettings, report_fd: int) -> None:
    report = await run_checks(package, settings)
    with os.fdopen(report_fd, "wb") as output:
        output.write(report.model_dump_json().encode())
    # 超时的检查器还占着线程，正常退出会一直等它；报告已经写完，直接结束
    os._exit(0)


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s [%(name)s] %(message)s")
    settings = CheckerSettings()
    apply_limits(settings.checker_run_timeout_seconds)
    package = sys.stdin.buffer.read(PACKAGE_MAX_BYTES + 1)
    if len(package) > PACKAGE_MAX_BYTES:
        logging.error("制品超过 %s 字节", PACKAGE_MAX_BYTES)
        sys.exit(EXIT_TOO_LARGE)
    # 库里有往标准输出打印的，换到标准错误，免得混进报告
    report_fd = os.dup(sys.stdout.fileno())
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    asyncio.run(_check(package, settings, report_fd))


if __name__ == "__main__":
    main()
