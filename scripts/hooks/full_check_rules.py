"""识别 shell 命令里的全量检查和定向测试，供 full_check_guard.py 调用。

只做纯分析：输入命令文本、起始目录和仓库根目录，输出这条命令会跑哪些全量检查、
点名了哪些测试文件，不读写文件。
命令怎么切成片段和参数见 full_check_shell.py，各命令的选项表见 full_check_options.py。

- 算全量：不带测试文件的 vitest、pytest（只用 -m 或目录缩小的仍算），项目根目录的
  pnpm test / lint / typecheck / build，不带文件参数的 eslint，make check*，scripts/check.ps1。
- 不算：带测试文件或源文件的定向运行（vitest related、pytest 文件、-k、--lf），
  带 --filter 的单包 typecheck / build，以及只是提到这些命令的 echo、grep、here-doc 正文。
- 定向测试只认点名了文件的 pytest、vitest run；-k、-t、--lf、related 这类只跑一部分的，
  不当成「这个文件跑过了」。
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from full_check_options import (
    ESLINT_VALUE_OPTIONS,
    MAKE_VALUE_OPTIONS,
    MARKER_OPTIONS,
    NPM_PREFIX,
    NPM_VALUE_OPTIONS,
    NPM_WORKSPACES,
    NPX_VALUE_OPTIONS,
    PNPM_DIRS,
    PNPM_FILTERS,
    PNPM_RECURSIVE,
    PNPM_VALUE_OPTIONS,
    PYTEST_NARROWING,
    PYTEST_VALUE_OPTIONS,
    PYTHON_VALUE_OPTIONS,
    UV_DIRS,
    UV_VALUE_OPTIONS,
    VITEST_FULL_SUBCOMMANDS,
    VITEST_NARROWING,
    VITEST_SUBCOMMANDS,
    VITEST_VALUE_OPTIONS,
)
from full_check_shell import (
    MODULE_OPTIONS,
    Options,
    last_value,
    leading_options,
    program,
    segments,
    split_options,
    without_prefixes,
)

FRONTEND = "frontend"
BACKEND = "backend"
EXECUTOR = "executor"
STORE_WEB = "store/web"
STORE_BACKEND = "store/backend"
PROJECTS = (STORE_WEB, STORE_BACKEND, EXECUTOR, FRONTEND, BACKEND)  # 按前缀匹配，长的在前
JS_PROJECTS = frozenset({FRONTEND, STORE_WEB})
PYTHON_PROJECTS = frozenset({BACKEND, EXECUTOR, STORE_BACKEND})
SINGLE_PACKAGE_PROJECTS = frozenset({STORE_WEB})  # 只有一个包，类型检查没法按包跑

TEST = "test"
LINT = "lint"
TYPECHECK = "typecheck"
BUILD = "build"
PYTEST = "pytest"
UNIT_MARKERS = "unit or security or contract"
OVERRIDE_NAME = "AGENT_FULL_CHECK"


@dataclass(frozen=True, order=True)
class Suite:
    """一项全量检查：项目 + 种类。pytest 的种类带上 -m 表达式和目录，vitest 的带上 --project。"""

    project: str
    kind: str

    @property
    def key(self) -> str:
        return f"{self.project}|{self.kind}"


@dataclass(frozen=True)
class TargetedRun:
    """点名了测试文件的一次运行。files 是相对仓库根目录的路径，pytest 的可以带 ::用例。"""

    files: frozenset[str]


Run = Suite | TargetedRun
JS_KINDS = (LINT, TYPECHECK, TEST, BUILD)
FRONTEND_ALL = tuple(Suite(FRONTEND, kind) for kind in JS_KINDS)
STORE_WEB_ALL = tuple(Suite(STORE_WEB, kind) for kind in JS_KINDS)
MAKE_TARGETS: dict[str, tuple[Suite, ...]] = {
    "check-backend": (Suite(BACKEND, f"{PYTEST} -m {UNIT_MARKERS}"),),
    "check-executor": (Suite(EXECUTOR, PYTEST),),
    "check-store": (Suite(STORE_BACKEND, PYTEST), *STORE_WEB_ALL),
    "check-frontend": FRONTEND_ALL,
}
MAKE_TARGETS["check"] = tuple(suite for suites in MAKE_TARGETS.values() for suite in suites)
CHECK_SCRIPT = "check.ps1"
CHECK_SCRIPT_TARGETS = {
    "all": "check",
    "backend": "check-backend",
    "executor": "check-executor",
    "store": "check-store",
    "frontend": "check-frontend",
}

DEFAULT_TEST_DIRS = frozenset({".", "tests"})
MODULE_DEPTH = 2  # tests/unit/toolhub 到了模块这一层，tests/unit 还是一大类
CD_COMMANDS = frozenset({"cd", "pushd", "chdir", "set-location", "sl", "push-location"})
SHELL_COMMAND_FLAGS = frozenset({"-c", "-command", "/c"})
RUN_COMMANDS = frozenset({"run", "run-script"})
TOOL_NAMES = frozenset({"vitest", "eslint", PYTEST})
LINT_SCRIPTS = frozenset({"lint", "lint:eslint"})
WHOLE_SCRIPTS = {TYPECHECK: TYPECHECK, BUILD: BUILD}

PYTHON_NAME = re.compile(r"python(\d+(\.\d+)*)?|py")
GIT_BASH_DRIVE = re.compile(r"^/([A-Za-z])(?=/|$)")
OVERRIDE = re.compile(rf"{OVERRIDE_NAME}\s*=\s*['\"]?1\b")
PYTEST_FILE = re.compile(r"\.py$|::")
CASE_MARK = "::"


@dataclass(frozen=True)
class Context:
    """命令片段的运行目录和仓库根目录（都已 normpath）。"""

    cwd: str
    root: str

    def moved(self, raw: str) -> Context:
        """cd 之后：相对路径接在当前目录后面，Git Bash 的 /c/… 换成 c:/…。"""
        path = GIT_BASH_DRIVE.sub(lambda match: f"{match.group(1)}:", raw)
        joined = os.path.join(self.cwd, os.path.expanduser(path))
        return Context(os.path.normpath(joined), self.root)

    def relative(self) -> str | None:
        try:
            rel = os.path.relpath(os.path.normcase(self.cwd), os.path.normcase(self.root))
        except ValueError:  # Windows 上不同盘符
            return None
        rel = rel.replace("\\", "/")
        return None if rel == ".." or rel.startswith("../") else rel

    def in_repo(self, names: Iterable[str]) -> frozenset[str]:
        """命令参数里的文件换成相对仓库根目录的路径，::用例 原样保留；仓库外的去掉。"""
        found: set[str] = set()
        for name in names:
            path, mark, case = name.partition(CASE_MARK)
            rel = self.moved(path).relative()
            found.update([f"{rel}{mark}{case}"] if rel else [])
        return frozenset(found)

    def project(self) -> str | None:
        rel = self.relative()
        if rel is None:
            return None
        return next((p for p in PROJECTS if rel == p or rel.startswith(f"{p}/")), None)

    def at_project_root(self) -> bool:
        return self.relative() in PROJECTS


@dataclass(frozen=True)
class Scope:
    """package.json 脚本的运行范围：带 --filter 只跑单包，-r 跑全部包。"""

    filtered: bool = False
    recursive: bool = False


def is_overridden(command: str) -> bool:
    """命令里写了 AGENT_FULL_CHECK=1（Bash 前缀或 PowerShell 的 $env:）：明确要跑全量。"""
    return OVERRIDE.search(command) is not None


def is_main_agent_only(suite: Suite) -> bool:
    """子代理不能跑的。例外：单包项目的类型检查，pytest 只跑 tests 下某个模块的目录。"""
    if suite.kind == TYPECHECK:
        return suite.project not in SINGLE_PACKAGE_PROJECTS
    folders = [part for part in suite.kind.split() if "/" in part]
    if not suite.kind.startswith(PYTEST) or not folders:
        return True
    return any(folder.count("/") < MODULE_DEPTH for folder in folders)


def full_runs(command: str, cwd: str, root: str) -> list[Suite]:
    """command 会跑的全量检查，去重并排序。cwd 是命令开始时所在目录，命令里的 cd 影响后面的片段。"""
    return sorted({run for run in _runs(command, cwd, root) if isinstance(run, Suite)})


def targeted_files(command: str, cwd: str, root: str) -> frozenset[str]:
    """command 里点名要跑的测试文件，相对仓库根目录。"""
    runs = _runs(command, cwd, root)
    return frozenset(name for run in runs if isinstance(run, TargetedRun) for name in run.files)


def _runs(command: str, cwd: str, root: str) -> list[Run]:
    context = Context(os.path.normpath(cwd), os.path.normpath(root))
    found: list[Run] = []
    for tokens in segments(command):
        if program(tokens[0]) in CD_COMMANDS:
            context = _after_cd(context, tokens[1:])
        else:
            found += _dispatch(tokens, context)
    return found


def _after_cd(context: Context, args: list[str]) -> Context:
    targets = [arg for arg in args if not arg.startswith("-")]
    return context.moved(targets[0]) if targets else context


def _moved_by(context: Context, options: Options, names: frozenset[str]) -> Context:
    directory = last_value(options, names)
    return context.moved(directory) if directory else context


# ---------------------------------------------------------------- 各个命令


def _dispatch(tokens: list[str], context: Context) -> list[Run]:
    tokens = without_prefixes(tokens)
    if not tokens:
        return []
    name, args = program(tokens[0]), tokens[1:]
    if name == CHECK_SCRIPT:
        return _check_script(args)
    if PYTHON_NAME.fullmatch(name):
        return _python(args, context)
    handler = HANDLERS.get(name)
    return handler(args, context) if handler else []


def _uv(args: list[str], context: Context) -> list[Run]:
    if args[:1] != ["run"]:
        return []
    options, rest = leading_options(args[1:], UV_VALUE_OPTIONS)
    context = _moved_by(context, options, UV_DIRS)
    module = last_value(options, MODULE_OPTIONS)
    return _dispatch([module, *rest] if module else rest, context)


def _npx(args: list[str], context: Context) -> list[Run]:
    options, rest = leading_options(args, NPX_VALUE_OPTIONS)
    return _dispatch(rest, _moved_by(context, options, NPM_PREFIX))


def _script_of(rest: list[str]) -> tuple[str, list[str]]:
    """pnpm / npm 的「run 脚本名 参数…」或「脚本名 参数…」。"""
    if rest[:1] and rest[0] in RUN_COMMANDS:
        rest = rest[1:]
    return (rest[0], rest[1:]) if rest else ("", [])


def _pnpm(args: list[str], context: Context) -> list[Run]:
    options, rest = leading_options(args, PNPM_VALUE_OPTIONS)
    context = _moved_by(context, options, PNPM_DIRS)
    if rest[:1] == ["exec"]:
        return _dispatch(rest[1:], context)
    script, script_args = _script_of(rest)
    if script in TOOL_NAMES:  # pnpm vitest run：没有同名脚本时 pnpm 直接跑依赖里的命令
        return _dispatch([script, *script_args], context)
    filtered = bool(PNPM_FILTERS.intersection(options) or PNPM_FILTERS.intersection(script_args))
    recursive = bool(PNPM_RECURSIVE.intersection(options))
    return _script(script, script_args, context, Scope(filtered=filtered, recursive=recursive))


def _npm(args: list[str], context: Context) -> list[Run]:
    options, rest = leading_options(args, NPM_VALUE_OPTIONS)
    context = _moved_by(context, options, NPM_PREFIX)
    script, script_args = _script_of([TEST, *rest[1:]] if rest[:1] == ["t"] else rest)
    scope = Scope(filtered=bool(NPM_WORKSPACES.intersection(options)))
    return _script(script, script_args, context, scope)


def _script(name: str, args: list[str], context: Context, scope: Scope) -> list[Run]:
    """package.json 脚本：在项目根目录（或 -r）、不带 --filter 跑才算全量。"""
    project = context.project()
    whole = scope.recursive or context.at_project_root()
    if project is None or project not in JS_PROJECTS or scope.filtered or not whole:
        return []
    if name == TEST:
        return _vitest(["run", *args], context)
    if name in LINT_SCRIPTS:
        return [Suite(project, LINT)]
    kind = WHOLE_SCRIPTS.get(name)
    return [Suite(project, kind)] if kind else []


def _make(args: list[str], _context: Context) -> list[Run]:
    _, targets = split_options(args, MAKE_VALUE_OPTIONS)
    return [suite for target in targets for suite in MAKE_TARGETS.get(target, ())]


def _check_script(args: list[str]) -> list[Run]:
    """scripts/check.ps1 [-Target] all|backend|executor|store|frontend|openapi，默认 all。"""
    lowered = [arg.lower() for arg in args]
    values = lowered[lowered.index("-target") + 1 :] if "-target" in lowered else lowered
    target = next((value for value in values if not value.startswith("-")), "all")
    name = CHECK_SCRIPT_TARGETS.get(target)
    return list(MAKE_TARGETS[name]) if name else []


def _shell(args: list[str], context: Context) -> list[Run]:
    """bash -c "…"、pwsh -Command "…" 里的命令照样识别；pwsh -File check.ps1 同 check.ps1。"""
    for index, arg in enumerate(args):
        if arg.lower() in SHELL_COMMAND_FLAGS:
            return _runs(" ".join(args[index + 1 :]), context.cwd, context.root)
        if program(arg) == CHECK_SCRIPT:
            return _check_script(args[index + 1 :])
    return []


def _python(args: list[str], context: Context) -> list[Run]:
    """python [-X utf8 …] -m pytest …；python 某脚本.py 不算。"""
    index = 0
    while index < len(args) - 1:
        arg = args[index]
        if arg == "-m":
            return _pytest(args[index + 2 :], context) if args[index + 1] == PYTEST else []
        if not arg.startswith("-"):
            break
        index += 2 if arg in PYTHON_VALUE_OPTIONS else 1
    return []


def _pytest(args: list[str], context: Context) -> list[Run]:
    project = context.project()
    if project is None or project not in PYTHON_PROJECTS:
        return []
    options, positionals = split_options(args, PYTEST_VALUE_OPTIONS)
    files = [arg for arg in positionals if PYTEST_FILE.search(arg)]
    if PYTEST_NARROWING.intersection(options):
        return []
    if files and len(files) == len(positionals):
        return [TargetedRun(context.in_repo(files))]
    folders = {os.path.normpath(arg).replace("\\", "/") for arg in positionals if arg not in files}
    marker = last_value(options, MARKER_OPTIONS)
    parts = [PYTEST, *(["-m", " ".join(marker.split())] if marker else [])]
    return [Suite(project, " ".join([*parts, *sorted(folders - DEFAULT_TEST_DIRS)]))]


def _vitest(args: list[str], context: Context) -> list[Run]:
    project = context.project()
    if project is None or project not in JS_PROJECTS:
        return []
    explicit = bool(args[:1]) and args[0] in VITEST_SUBCOMMANDS
    command, rest = (args[0], args[1:]) if explicit else ("run", args)
    options, positionals = split_options(rest, VITEST_VALUE_OPTIONS)
    if command not in VITEST_FULL_SUBCOMMANDS or VITEST_NARROWING.intersection(options):
        return []
    if positionals:
        return [TargetedRun(context.in_repo(positionals))]
    projects = sorted(set(options.get("--project", [])))
    return [Suite(project, " ".join([TEST, *(f"--project {name}" for name in projects)]))]


def _eslint(args: list[str], context: Context) -> list[Run]:
    project = context.project()
    if project is None or project not in JS_PROJECTS:
        return []
    _, targets = split_options(args, ESLINT_VALUE_OPTIONS)
    if targets and not any(_directory_like(target) for target in targets):
        return []
    return [Suite(project, LINT)]


def _directory_like(path: str) -> bool:
    return os.path.splitext(path.rstrip("/\\"))[1] == ""


Handler = Callable[[list[str], Context], list[Run]]
HANDLERS: dict[str, Handler] = {
    "uv": _uv,
    "npx": _npx,
    "pnpm": _pnpm,
    "npm": _npm,
    "make": _make,
    PYTEST: _pytest,
    "py.test": _pytest,
    "vitest": _vitest,
    "eslint": _eslint,
    "bash": _shell,
    "sh": _shell,
    "pwsh": _shell,
    "powershell": _shell,
    "cmd": _shell,
}
