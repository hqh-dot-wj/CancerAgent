"""跑外部扫描器（docs/design/store-v1.md 4.6）：GuardDog、gitleaks、Cisco skill-scanner。

- 各装在自己的隔离环境里，按版本和校验和固定：清单在 store/backend/scanners/ 和 Dockerfile.checker，
  这里的版本号要和它们一致，tests/unit/test_checker_image.py 里有比对；
- 只带跑程序要用的环境变量，没有代理和令牌；工作目录和家目录是临时建的空目录，包里的文件不会被当成
  扫描器自己的配置；
- 超时由 pipeline 统一管。找不到、出错退出、输出太大或者读不懂，都算检查器出错，不算通过。
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from app.checker.findings import CheckerError
from app.checker.process import Command, Completed, OutputTooLargeError, clean_env, run_command

logger = logging.getLogger(__name__)

TOOL_OUTPUT_MAX_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Tool:
    """name 是可执行文件名。exit_codes 是正常结束的退出码，别的都算出错。"""

    name: str
    version: str
    exit_codes: frozenset[int] = frozenset({0})


async def run_tool(
    tool: Tool, arguments: Sequence[str], *, scratch: Path, env: Mapping[str, str] | None = None
) -> Completed:
    executable = shutil.which(tool.name)
    if executable is None:
        raise CheckerError(f"没有找到 {tool.name}")
    home = scratch / f"{tool.name}-home"
    home.mkdir()
    command = Command(
        argv=(executable, *arguments),
        cwd=home,
        env=clean_env(home) | dict(env or {}),
        output_limit=TOOL_OUTPUT_MAX_BYTES,
    )
    try:
        done = await run_command(command)
    except OutputTooLargeError:
        raise CheckerError(f"{tool.name} 的输出太大") from None
    if done.exit_code not in tool.exit_codes:
        logger.warning("%s 退出码 %s：%s", tool.name, done.exit_code, done.stderr)
        raise CheckerError(f"{tool.name} 出错退出（{done.exit_code}）")
    return done


def parse_output[T](tool: Tool, adapter: TypeAdapter[T], raw: bytes) -> T:
    """输出的格式跟着版本走，对不上时不猜。"""
    try:
        return adapter.validate_json(raw)
    except ValidationError:
        logger.warning("%s 的输出不是约定的格式，共 %s 字节", tool.name, len(raw))
        raise CheckerError(f"{tool.name} 的输出读不懂") from None


def location(raw: str) -> tuple[str, int | None]:
    """把「路径:行号」拆开。"""
    path, _, line = raw.rpartition(":")
    return (path, int(line)) if path and line.isdecimal() else (raw, None)
