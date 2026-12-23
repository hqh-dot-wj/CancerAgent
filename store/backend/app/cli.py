"""store-cli：仓库的运维命令（docs/design/store-v1.md 4.2、5.5）。

在 store/backend 下运行：

- uv run python -m app.cli accounts …   建仓库人员的账号、生成重置链接
- uv run python -m app.cli tuf …        root 仪式、换在线密钥
- uv run python -m app.cli worker       启动 store-worker

各模块在自己的 cli.py 里用 register 加子命令，并把处理函数放进 handler；处理函数返回退出码。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

from app.accounts.cli import register as register_accounts
from app.jobs.cli import register as register_jobs
from app.tuf.cli import register as register_tuf

type Handler = Callable[[argparse.Namespace], int]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="store-cli", description="工具与技能仓库的运维命令")
    commands = parser.add_subparsers(dest="command", required=True)
    for register in (register_accounts, register_tuf, register_jobs):
        register(commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler: Handler = args.handler
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
