"""运行镜像的构建检查（docs/design/executor-v1.md 5.3）：Dockerfile 的最后一步跑，不合格就失败。

- 根文件系统上没有带 setuid、setgid 位的条目，也没有设备节点。构建时挂进来的 /proc、/sys、
  /dev 等不在根文件系统上，这一步看不到，由 tests/runner/test_sandbox.py 从容器的归档里补查 /dev；
- 没有 shell、pip、编译器；
- 运行器装好了：属主 root，谁都不能写，python -I 找得到 runner.runner 和它要的子模块
  （子进程 runner.child、出网的转发 runner.forward、脱敏 runner.redact、解包 runner.packaged、
  跑脚本 runner.script）；
- 预装的库都能导入；
- 运行环境清单（docs/design/store-v1.md 8.3）和装着的发行版逐项对得上，写法规范，谁都不能写；
- 解包用的挂载点 /pkg 是空目录。
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import stat
import sys

FORBIDDEN_PROGRAMS = (
    *("sh", "dash", "bash", "rbash", "zsh", "ksh", "csh", "tcsh", "busybox"),
    *("pip", "pip3", "pip3.13"),
    *("cc", "gcc", "g++", "c++", "clang", "tcc", "ld", "as"),
)
FORBIDDEN_MODULES = ("pip", "ensurepip")
PREINSTALLED = (
    *("httpx", "requests", "dateutil", "yaml", "numpy", "pandas"),
    *("docx", "pptx", "openpyxl", "xlsxwriter", "pypdf", "PIL.Image", "lxml.etree"),
    *("bs4", "jinja2", "markdown_it", "charset_normalizer"),
)
RUNNER_HOME = "/opt/runner"
RUNNER_MODULES = (
    *("runner.runner", "runner.child", "runner.forward", "runner.redact"),
    *("runner.packaged", "runner.script"),
)
RUNTIME_HOME = "/opt/agentplatform"
RUNTIME_FILE = f"{RUNTIME_HOME}/runtime.json"
RUNTIME_KEYS = {"name", "python_version", "distributions"}
CANONICAL_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")  # PEP 503 的规范写法
PACKAGE_MOUNT = "/pkg"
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


def writable_things(home: str) -> list[str]:
    """home 自己和里面的条目：要属主 root、谁都不能写。"""
    paths = [home]
    for top, dirs, files in os.walk(home):
        paths += [os.path.join(top, name) for name in [*dirs, *files]]
    states = [(path, os.lstat(path)) for path in paths]
    return [
        f"要属主 root、谁都不能写：{path}"
        for path, info in states
        if info.st_uid != 0 or info.st_mode & WRITE_BITS
    ]


def runner_problems() -> list[str]:
    problems = writable_things(RUNNER_HOME)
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


def listed_problems(listed: dict[str, str]) -> list[str]:
    """清单里的名字和版本，和装着的逐项比：少写、多写、版本不对都算。"""
    problems = [
        f"运行环境清单里的 {name} 写法不规范"
        for name in listed
        if CANONICAL_NAME.fullmatch(name) is None
    ]
    count = sum(1 for _ in importlib.metadata.distributions())
    if count != len(listed):
        problems.append(f"装着 {count} 个发行版，运行环境清单里有 {len(listed)} 个")
    for name, version in listed.items():
        try:
            actual = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            actual = "没有装"
        if actual != version:
            problems.append(f"运行环境清单里的 {name} 是 {version}，实际是 {actual}")
    return problems


def runtime_problems() -> list[str]:
    try:
        with open(RUNTIME_FILE, encoding="utf-8") as stream:
            data = json.load(stream)
        listed = {item["name"]: item["version"] for item in data["distributions"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"运行环境清单读不出来：{type(exc).__name__}：{exc}"]
    problems = writable_things(RUNTIME_HOME) + listed_problems(listed)
    if set(data) != RUNTIME_KEYS:
        problems.append("运行环境清单的字段不对")
    if list(listed) != sorted(listed) or len(listed) != len(data["distributions"]):
        problems.append("运行环境清单没有按名字排序，或者有重复的")
    version = platform.python_version()
    name = f"python-{version.rpartition('.')[0]}"
    if (data["name"], data["python_version"]) != (name, version):
        problems.append(f"运行环境清单的名字或版本和 Python {version} 对不上")
    return problems


def mount_problems() -> list[str]:
    if not os.path.isdir(PACKAGE_MOUNT) or os.listdir(PACKAGE_MOUNT):
        return [f"{PACKAGE_MOUNT} 要是空目录"]
    return writable_things(PACKAGE_MOUNT)


def main() -> int:
    problems = [*scan_root(), *forbidden_things(), *runner_problems(), *import_problems()]
    problems += [*runtime_problems(), *mount_problems()]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"运行镜像检查没通过：{len(problems)} 处", file=sys.stderr)
        return 1
    print("运行镜像检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
