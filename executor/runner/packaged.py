"""带包的执行里和进程无关的部分（docs/design/store-v1.md 8.2）：解包、找入口、收工作区。

- 函数包：解到 /pkg，从 /pkg/src 里导入入口的模块；
- 技能脚本：另把工作区快照解到 /workspace；跑完扫一遍，和解包时比出变化，有变化才打新的快照。
每次执行都从制品重新解开 /pkg，所以用户代码在里面改了什么，都留不到下一次。
包、工作区不合规抛 BundleError，由 runner.py 写成失败的结果帧。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from runner import package, snapshot
from runner.bundle import BundleError, shown
from runner.protocol import (
    ENV_IDEMPOTENCY_KEY,
    ENV_SKILL_DIR,
    ENV_WORKSPACE,
    KIND_SCRIPT,
    PACKAGE_DIR,
    PACKAGE_INVALID,
    WORKSPACE_DIR,
    ChangeInfo,
    RunnerRequest,
)


@dataclass(frozen=True, slots=True)
class Places:
    """包和工作区放在哪；测试换成临时目录。"""

    workspace: str = WORKSPACE_DIR
    package: str = PACKAGE_DIR


@dataclass(slots=True)
class Blocks:
    """请求那一行后面的两块原始字节。解开以后就放掉，不占着用户代码的内存。"""

    package: bytes = field(repr=False)
    workspace: bytes = field(default=b"", repr=False)

    def release(self) -> None:
        self.package = self.workspace = b""


@dataclass(frozen=True, slots=True)
class Program:
    """解好的包：子进程从哪里导入，脚本在哪，另加哪些环境变量。"""

    import_dir: str
    script_path: str = ""  # 函数包为空
    env: dict[str, str] = field(default_factory=dict)
    before: snapshot.Tree = field(default_factory=snapshot.Tree)  # 执行前的工作区


def _script_program(request: RunnerRequest, places: Places, before: snapshot.Tree) -> Program:
    skill = package.skill_dir(places.package)
    script = os.path.join(skill, *request["script"].split("/"))
    if not os.path.isfile(script):
        raise BundleError(PACKAGE_INVALID, f"包里没有脚本 {shown(request['script'])}")
    env = {
        ENV_SKILL_DIR: skill,
        ENV_WORKSPACE: places.workspace,
        ENV_IDEMPOTENCY_KEY: request["idempotency_key"],
    }
    return Program(import_dir=os.path.dirname(script), script_path=script, env=env, before=before)


def open_program(request: RunnerRequest, blocks: Blocks, places: Places) -> Program:
    """解开包和工作区；不合规抛 BundleError。"""
    package.unpack(blocks.package, places.package)
    before = snapshot.unpack(blocks.workspace, places.workspace)
    blocks.release()
    if request["kind"] == KIND_SCRIPT:
        return _script_program(request, places, before)
    return Program(import_dir=os.path.join(places.package, package.SOURCE_DIR))


def capture(workspace: str, before: snapshot.Tree) -> tuple[list[ChangeInfo], bytes]:
    """执行后的变化和新的快照。文件和目录都没变时快照为空；只多了、少了目录时没有变化可列。"""
    after = snapshot.scan(workspace)
    changes = snapshot.diff(before.files, after.files)
    if not changes and before.dirs == after.dirs:
        return [], b""
    return changes, snapshot.pack(workspace, after)
