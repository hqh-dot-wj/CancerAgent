"""一次检查起一个 `python -m app.checker`，用完就退（docs/design/store-v1.md 4.1、4.6）。

store-checker 的 HTTP 服务和开发用的本机检查都走这里。临时目录由这边建、这边删：检查进程可能被杀掉，
自己来不及收拾。
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app.checker.contracts import CheckReport
from app.checker.process import Command, Completed, OutputTooLargeError, clean_env, run_command
from app.checker.report import (
    REPORT_MAX_BYTES,
    CheckFailedError,
    CheckTimeoutError,
    parse_report,
)
from app.checker.settings import CheckerSettings

logger = logging.getLogger(__name__)

# 检查进程从这个目录导入 app
_BACKEND_ROOT = Path(__file__).resolve().parents[2]


def _settings_env(settings: CheckerSettings) -> dict[str, str]:
    """设置逐项传下去；空值也传，盖掉 .env 里的。"""
    values = settings.model_dump()
    return {f"STORE_{name.upper()}": str(value or "") for name, value in values.items()}


async def _run(package: bytes, settings: CheckerSettings) -> Completed:
    seconds = settings.checker_run_timeout_seconds
    with TemporaryDirectory(prefix="store-check-", ignore_cleanup_errors=True) as home:
        command = Command(
            argv=(sys.executable, "-m", "app.checker"),
            cwd=_BACKEND_ROOT,
            env=clean_env(Path(home)) | _settings_env(settings),
            output_limit=REPORT_MAX_BYTES,
            stdin=package,
            own_group=True,
        )
        try:
            async with asyncio.timeout(seconds):
                return await run_command(command)
        except TimeoutError:
            raise CheckTimeoutError(f"检查超过 {seconds} 秒没有跑完") from None
        except OutputTooLargeError:
            raise CheckFailedError("检查报告太大") from None


async def check_in_process(package: bytes, settings: CheckerSettings) -> CheckReport:
    """没有结论时抛 CheckFailedError。"""
    if sys.platform == "win32":
        # psycopg 要求 Windows 上用 Selector 事件循环，它起不了子进程，所以另开线程用 Proactor 的
        done = await asyncio.to_thread(
            lambda: asyncio.run(_run(package, settings), loop_factory=asyncio.ProactorEventLoop)
        )
    else:
        done = await _run(package, settings)
    if done.stderr:
        logger.warning("检查进程的日志：%s", done.stderr)
    if done.exit_code != 0:
        raise CheckFailedError(f"检查进程出错退出（{done.exit_code}）")
    return parse_report(done.stdout)
