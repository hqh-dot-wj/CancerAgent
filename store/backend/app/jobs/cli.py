"""启动 store-worker（docs/design/store-v1.md 4.1）。

- 启动前检查 worker 要的设置，缺了就逐条打印，以非零退出；
- 收到 SIGTERM 或 Ctrl+C 后不再取新任务，手上的跑完再退出；再来一次就立刻退出，没跑完的任务等租约
  过期后重跑；
- 分两路跑：检查一个包可能要好几分钟，签名（吊销、重签）不排在它后面。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from types import FrameType
from typing import Any

from pydantic import ValidationError

from app.checker.runner import build_check_runner
from app.config import StoreSettings, get_settings, settings_problem
from app.database import StoreDatabaseManager
from app.enums import JobKind
from app.jobs.context import JobContext
from app.jobs.scheduler import Scheduler
from app.jobs.worker import Worker
from app.middleware import configure_logging
from app.publishers.dns import SystemTxtResolver
from app.storage import S3PackageStorage
from app.tuf.signers import UriSignerProvider

logger = logging.getLogger(__name__)

LANES = (
    (JobKind.PUBLISH_CHANGES, JobKind.RESIGN),
    (JobKind.CHECK_VERSION, JobKind.VERIFY_NAMESPACE),
)
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
EXIT_INTERRUPTED = 130


@contextmanager
def stop_on_signals(stop: asyncio.Event) -> Iterator[None]:
    """用 signal.signal：Windows 的事件循环没有 add_signal_handler。"""
    loop = asyncio.get_running_loop()
    previous = {signum: signal.getsignal(signum) for signum in STOP_SIGNALS}

    def begin_stop() -> None:
        logger.info("收到停止信号，手上的任务跑完就退出")
        stop.set()

    def on_signal(signum: int, _frame: FrameType | None) -> None:
        # 换回原来的处理：再来一次信号就照默认的办，立刻退出
        signal.signal(signum, previous[signal.Signals(signum)])
        loop.call_soon_threadsafe(begin_stop)

    for signum in STOP_SIGNALS:
        signal.signal(signum, on_signal)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


async def serve(settings: StoreSettings) -> None:
    stop = asyncio.Event()
    database = StoreDatabaseManager(settings)
    ctx = JobContext(
        settings=settings,
        session_factory=database.session_factory,
        storage=S3PackageStorage(settings),
        checker=build_check_runner(settings),
        dns=SystemTxtResolver(settings.dns_resolver_list(), settings.dns_timeout_seconds),
        signers=UriSignerProvider(
            settings.signer_uris(), hsm_pin=settings.tuf_hsm_pin.get_secret_value()
        ),
    )
    lanes = [Worker(ctx, kinds) for kinds in LANES]
    try:
        with stop_on_signals(stop):
            logger.info("store-worker 已启动")
            await asyncio.gather(Scheduler(ctx).run(stop), *(lane.run(stop) for lane in lanes))
    finally:
        await database.dispose()
    logger.info("store-worker 已停止")


def _start(_args: argparse.Namespace) -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        print(f"设置不对：{settings_problem(exc)}", file=sys.stderr)
        return 1
    problems = settings.worker_problems()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    configure_logging(
        settings.log_level, json_output=settings.log_json or settings.app_env == "prod"
    )
    try:
        # psycopg 的 async 在 Windows 上要 Selector 事件循环
        asyncio.run(serve(settings), loop_factory=asyncio.SelectorEventLoop)
    except KeyboardInterrupt:
        return EXIT_INTERRUPTED
    return 0


def register(commands: Any) -> None:
    parser = commands.add_parser("worker", help="启动后台任务进程")
    parser.set_defaults(handler=_start)
