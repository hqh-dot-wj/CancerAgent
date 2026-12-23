"""PackagePorts 的装配：仓库、运行环境清单、对象存储里的制品（docs/design/store-v1.md 7.1、8.3）。

构造时不连任何服务：api、worker 启动和单测都会构造一份。
"""

from __future__ import annotations

from app.toolhub.executor.client import ExecutorCaller
from app.toolhub.packages.archives import ObjectArchives
from app.toolhub.packages.ports import PackagePorts
from app.toolhub.packages.runtimes import ExecutorRuntimes
from app.toolhub.service import ToolhubDeps
from app.toolhub.store_client.client import build_store_client

__all__ = ["ExecutorRuntimes", "ObjectArchives", "build_package_ports"]


def build_package_ports(deps: ToolhubDeps, executor: ExecutorCaller) -> PackagePorts:
    return PackagePorts(
        store=build_store_client(deps.settings, deps.session_factory),
        runtimes=ExecutorRuntimes(executor),
        archives=ObjectArchives(deps.storage),
    )
