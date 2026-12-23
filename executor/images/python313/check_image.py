"""运行镜像的构建检查（docs/design/executor-v1.md 5.3）：Dockerfile 的最后一步跑，不合格就失败。

- 根文件系统上没有带 setuid、setgid 位的条目，也没有设备节点。构建时挂进来的 /proc、/sys、
  /dev 等不在根文件系统上，这一步看不到，由 tests/runner/test_sandbox.py 从容器的归档里补查 /dev；
- 没有 shell、pip、编译器；
- 运行器装好了：属主 root，谁都不能写，python -I 找得到 runner.runner 和它要的子模块
  （子进程 runner.child、出网的转发 runner.forward、脱敏 runner.redact）；
- 预装的库都能导入。
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import stat
import sys

FORBIDDEN_PROGRAMS = (
    *("sh", "dash", "bash", "rbash", "zsh", "ksh", "csh", "tcsh", "busybox"),
    *("pip", "pip3", "pip3.13"),
    *("cc", "gcc", "g++", "c++", "clang", "tcc", "ld", "as"),
)
FORBIDDEN_MODULES = ("pip", "ensurepip")
PREINSTALLED = ("httpx", "requests", "dateutil", "yaml", "numpy", "pandas")
RUNNER_HOME = "/opt/runner"
RUNNER_MODULES = ("runner.runner", "runner.child", "runner.forward", "runner.redact")
SEARCH_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
SPECIAL_BITS = stat.S_ISUID | stat.S_ISGID
WRITE_BITS = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH


def _entry_problem(path: str, root_dev: int) -> str | None:
    info = os.lstat(path)
    if info.st_dev != root_dev or stat.S_ISLNK(info.st_mode):
        return None
    if stat.S_ISCHR(info.st_mode) or stat.S_ISBLK(info.st_mode):
        return f"设备节点：{path}"
    if info.st_mode & SPECIAL_BITS:
        return f"带 setuid 或 setgid 位：{path}"
    return None


def scan_root() -> list[str]:
    """根文件系统上的设备节点和带 setuid、setgid 位的条目；不进入别的挂载点。"""
    root_dev = os.lstat("/").st_dev
    problems: list[str] = []
    for top, dirs, files in os.walk("/"):
        dirs[:] = [name for name in dirs if os.lstat(os.path.join(top, name)).st_dev == root_dev]
        for name in [*dirs, *files]:
            problem = _entry_problem(os.path.join(top, name), root_dev)
            if problem is not None:
                problems.append(problem)
    return problems


def forbidden_things() -> list[str]:
    found = [
        f"不该有的程序：{path}"
        for path in (shutil.which(name, path=SEARCH_PATH) for name in FORBIDDEN_PROGRAMS)
        if path
    ]
    found += [
        f"不该有的模块：{name}"
        for name in FORBIDDEN_MODULES
        if importlib.util.find_spec(name) is not None
    ]
    return found


def runner_problems() -> list[str]:
    problems: list[str] = []
    for top, dirs, files in os.walk(RUNNER_HOME):
        for name in [*dirs, *files]:
            info = os.lstat(os.path.join(top, name))
            if info.st_uid != 0 or info.st_mode & WRITE_BITS:
                problems.append(f"运行器的文件要属主 root、谁都不能写：{os.path.join(top, name)}")
    problems += [
        f"python -I 找不到 {name}"
        for name in RUNNER_MODULES
        if importlib.util.find_spec(name) is None
    ]
    return problems


def import_problems() -> list[str]:
    problems: list[str] = []
    for name in PREINSTALLED:
        try:
            importlib.import_module(name)
        except ImportError as exc:
            problems.append(f"预装的库导入失败：{name}：{exc}")
    return problems


def main() -> int:
    problems = [*scan_root(), *forbidden_things(), *runner_problems(), *import_problems()]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"运行镜像检查没通过：{len(problems)} 处", file=sys.stderr)
        return 1
    print("运行镜像检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
