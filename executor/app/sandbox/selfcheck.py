"""启动自检（docs/design/executor-v1.md 第 3 节）。生产和预发自检不过就拒绝启动，/readyz 返回结果。

- docker info 里有要用的运行时：runsc 模式要 runsc 和 runsc-egress，开发模式要 runc；
  runsc 的两个运行时：路径和 EXECUTOR_RUNSC_PATH 一致，带 --network=none，
  只有 runsc-egress 带 --host-uds=open，不带 --network=host、--allow-flag-override、
  --ignore-cgroups、--net-raw、--oci-seccomp 和任何 TESTONLY-* 参数（参数要写成 --名字=值）；
- 运行镜像在本地，没有就拉（生产和预发按摘要），拿到本地镜像 ID 给池用；
- runsc --version 的发布日期不早于 EXECUTOR_RUNSC_MIN_RELEASE（没钉住也算不过）；
- 运行镜像里有写法正确的运行环境清单（store-v1.md 8.3），读出来给 GET /v1/runtimes 用。
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from app.config import ExecutorSettings
from app.runtimes import ManifestError, RuntimeManifest, read_runtime
from app.sandbox.driver import DriverError, EngineInfo, SandboxDriver, managed_labels
from app.sandbox.spec import RUNC, RUNSC, RUNSC_EGRESS

logger = logging.getLogger(__name__)

RUNSC_VERSION_TIMEOUT_S = 10.0
RELEASE_PATTERN = re.compile(rb"release-(\d{8})")
FORBIDDEN_FLAGS = frozenset({"allow-flag-override", "ignore-cgroups", "net-raw", "oci-seccomp"})
TESTONLY_PREFIX = "testonly"
FALSE_VALUES = frozenset({"false", "0"})

VersionReader = Callable[[str], Awaitable[bytes]]


@dataclass(frozen=True, slots=True)
class SelfCheck:
    problems: tuple[str, ...]
    image_id: str | None  # 运行镜像的本地 ID；拿不到时为空
    runtime: RuntimeManifest | None = None  # 镜像里的运行环境；拿不到镜像、读不出来时为空


def _flags(args: Iterable[str]) -> dict[str, str]:
    """--name=value 拆成小写的名字和值；只写名字的布尔参数记成 true。"""
    flags: dict[str, str] = {}
    for arg in args:
        name, _, value = arg.lstrip("-").partition("=")
        flags[name.lower()] = value.lower() or "true"
    return flags


def runsc_arg_problems(name: str, args: Iterable[str], *, egress: bool) -> list[str]:
    flags = _flags(args)
    problems: list[str] = []
    if flags.get("network") != "none":
        problems.append(f"运行时 {name} 要带 --network=none")
    wanted_uds = "open" if egress else "none"
    if flags.get("host-uds", "none") != wanted_uds:
        problems.append(f"运行时 {name} 的 --host-uds 要是 {wanted_uds}")
    bad = sorted(
        flag
        for flag, value in flags.items()
        if (flag in FORBIDDEN_FLAGS and value not in FALSE_VALUES)
        or flag.startswith(TESTONLY_PREFIX)
    )
    if bad:
        problems.append(f"运行时 {name} 带了不允许的参数：{', '.join(bad)}")
    return problems


def runtime_problems(info: EngineInfo, settings: ExecutorSettings) -> list[str]:
    if settings.sandbox_runtime == RUNC:
        return [] if RUNC in info.runtimes else ["Docker 里没有 runc 运行时"]
    problems: list[str] = []
    for name, egress in ((RUNSC, False), (RUNSC_EGRESS, True)):
        runtime = info.runtimes.get(name)
        if runtime is None:
            problems.append(f"Docker 里没有注册运行时 {name}")
            continue
        if runtime.path != settings.runsc_path:
            problems.append(f"运行时 {name} 的路径不是 {settings.runsc_path}")
        problems += runsc_arg_problems(name, runtime.args, egress=egress)
    return problems


async def read_runsc_version(path: str) -> bytes:
    """跑 runsc --version；超时就杀掉。"""
    process = await asyncio.create_subprocess_exec(
        path,
        "--version",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(RUNSC_VERSION_TIMEOUT_S):
            stdout, _ = await process.communicate()
    except TimeoutError:
        process.kill()
        await process.wait()
        raise
    return stdout


async def runsc_release_problems(
    settings: ExecutorSettings, read_version: VersionReader
) -> list[str]:
    if not settings.runsc_min_release:
        return ["没有钉住 runsc 的发布日期（EXECUTOR_RUNSC_MIN_RELEASE）"]
    try:
        output = await read_version(settings.runsc_path)
    except (OSError, TimeoutError) as exc:
        return [f"读不到 runsc 的版本：{type(exc).__name__}"]
    match = RELEASE_PATTERN.search(output)
    if match is None:
        return ["runsc --version 的输出里没有发布日期"]
    release = match.group(1).decode("ascii")
    logger.info("runsc 版本 release-%s，钉住的是 %s", release, settings.runsc_min_release)
    if release < settings.runsc_min_release:
        return [f"runsc 的发布日期 {release} 早于钉住的 {settings.runsc_min_release}"]
    return []


async def ensure_image(driver: SandboxDriver, image: str) -> tuple[str | None, list[str]]:
    """运行镜像的本地 ID；本地没有就拉一次。"""
    if not image:
        return None, ["没有配置运行镜像（EXECUTOR_RUNTIME_IMAGE）"]
    try:
        image_id = await driver.image_id(image)
        if image_id is None:
            logger.info("运行镜像不在本地，开始拉取")
            await driver.pull(image)
            image_id = await driver.image_id(image)
    except DriverError as exc:
        return None, [f"运行镜像 {image} 拿不到：{exc.detail}"]
    if image_id is None:
        return None, [f"运行镜像 {image} 拉取后仍不在本地"]
    return image_id, []


async def _runtime(
    driver: SandboxDriver, settings: ExecutorSettings, image_id: str
) -> tuple[RuntimeManifest | None, list[str]]:
    try:
        labels = managed_labels(settings.extra_label_map)
        return await read_runtime(driver, image_id, labels), []
    except ManifestError as exc:
        return None, [f"运行镜像里的运行环境清单不可用：{exc}"]


async def run_selfcheck(
    driver: SandboxDriver,
    settings: ExecutorSettings,
    *,
    read_version: VersionReader = read_runsc_version,
) -> SelfCheck:
    try:
        info = await driver.info()
    except DriverError as exc:
        return SelfCheck(problems=(f"连不上 Docker：{exc.detail}",), image_id=None)
    problems = runtime_problems(info, settings)
    image_id, image_problems = await ensure_image(driver, settings.runtime_image)
    problems += image_problems
    runtime: RuntimeManifest | None = None
    if image_id is not None:
        runtime, runtime_file_problems = await _runtime(driver, settings, image_id)
        problems += runtime_file_problems
    if settings.sandbox_runtime == RUNSC:
        problems += await runsc_release_problems(settings, read_version)
    return SelfCheck(problems=tuple(problems), image_id=image_id, runtime=runtime)
