"""Claude Code 项目钩子：约束智能体跑测试和全量检查的频率。

由 .claude/settings.json 的 PreToolUse(Bash|PowerShell) 调用：full_check_guard.py pre-shell。
一件活写完再跑相关的测试，全量在一项工作收尾时跑一次。命令里有全量检查（怎么算全量见
full_check_rules.py）时：

- 命令来自子代理（事件里有 agent_id）：拦下，写了放行标记也一样。全量由主代理合并后统一跑一次；
- 上次同一项检查之后（NO_CHANGE_HOURS 小时内），这个项目下没有文件改动：拦下，结果不会变；
- 上次同一项检查在 RECENT_MINUTES 分钟内，之后只改了不超过 SMALL_CHANGE_FILES 个文件，
  且没改配置（package.json、pyproject.toml、conftest.py 这类）：拦下，列出改过的文件和定向命令；
- 一条命令包含几项全量检查（make check-frontend）时，每一项都该拦才拦；
- 主代理在命令里写了 AGENT_FULL_CHECK=1：放行，用于收尾复核、环境变了（如刚启动 Docker）要重跑。

命令里只有点名文件的测试时：同一个代理在同一件活里（同一条用户消息），RECENT_MINUTES 分钟内
刚跑过这些文件、都通过了，就拦一次；原样再发一次放行。上次没通过、看不出结果的不拦。
上次的结果从执行记录里找，见 check_history.py。

全量放行时记下开始时间，存在系统临时目录（环境变量 FULL_CHECK_STATE 可改位置），各会话、
各子代理共用。和 agent_guard.py 一样只是减速带：依据是命令文本和文件修改时间。
自身出错时放行，原因写到 stderr，不能因此拦下所有命令。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Iterable, Mapping
from pathlib import Path

from agent_guard import block, read_event, tool_input
from check_history import AGENT_ID, commands_since, last_clean_pass, transcript_of
from full_check_rules import (
    JS_PROJECTS,
    LINT,
    OVERRIDE_NAME,
    TEST,
    TYPECHECK,
    Suite,
    full_runs,
    is_main_agent_only,
    is_overridden,
    targeted_files,
)

ROOT = Path(__file__).resolve().parents[2]
SECONDS_PER_MINUTE = 60
MINUTES_PER_HOUR = 60
RECENT_MINUTES = 30
NO_CHANGE_HOURS = 12
RECENT_SECONDS = RECENT_MINUTES * SECONDS_PER_MINUTE
NO_CHANGE_SECONDS = NO_CHANGE_HOURS * MINUTES_PER_HOUR * SECONDS_PER_MINUTE
SMALL_CHANGE_FILES = 5
LIST_LIMIT = 8
DIGEST_LENGTH = 12
ERROR_EXIT_CODE = 1
STATE_ENV = "FULL_CHECK_STATE"
PACKAGE_ROOTS = frozenset({"apps", "packages"})
PACKAGE_DEPTH = 2  # apps/admin、packages/shared

SKIP_DIRS = frozenset(
    {
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "coverage",
        "htmlcov",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".vite",
        ".turbo",
        ".git",
        ".pnpm-store",
    }
)
SKIP_FILE = re.compile(r"\.(pyc|tsbuildinfo|log|tmp)$|^\.coverage|^\.(eslint|stylelint)cache$")
WIDE_FILE = re.compile(
    r"(^|/)(conftest\.py|pyproject\.toml|uv\.lock|package\.json|pnpm-lock\.yaml"
    r"|tsconfig[^/]*\.json|(vite|vitest)\.config\.[cm]?[jt]s|eslint\.config\.[cm]?js)$"
)
JS_TEST = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
JS_SOURCE = re.compile(r"\.([cm]?[jt]sx?|vue)$")
STYLE = re.compile(r"\.(s?css|vue)$")
PYTHON_TEST = re.compile(r"(^|/)test_[^/]*\.py$")


def main(argv: list[str]) -> int:
    if isinstance(sys.stderr, io.TextIOWrapper):
        sys.stderr.reconfigure(encoding="utf-8")
    if argv[:1] != ["pre-shell"]:
        return block("用法：full_check_guard.py pre-shell")
    try:
        state_file = state_path(ROOT)
        return pre_shell(read_event(), root=ROOT, state_file=state_file, now=time.time())
    except Exception as exc:  # 只是减速带：自身出错时放行，不能因此拦下所有命令
        sys.stderr.write(f"full_check_guard 出错，已放行：{exc!r}\n")
        return ERROR_EXIT_CODE


def pre_shell(event: dict[str, object], *, root: Path, state_file: Path, now: float) -> int:
    command = tool_input(event).get("command")
    cwd = event.get("cwd")
    if not isinstance(command, str):
        return 0
    cwd = cwd if isinstance(cwd, str) else str(root)
    suites = full_runs(command, cwd, str(root))
    if not suites:
        files = targeted_files(command, cwd, str(root))
        passed = last_pass(event, files, root, now)
        return 0 if passed is None else block(repeat_message(len(files), now - passed))
    barred = [suite for suite in suites if is_main_agent_only(suite)]
    if event.get(AGENT_ID) and barred:
        return block(subagent_message(barred))
    state = load_state(state_file)
    if not is_overridden(command):
        reasons = [hold_reason(suite, state, root, now) for suite in suites]
        if all(reasons):
            return block(blocked_message([reason for reason in reasons if reason]))
    save_state(state_file, {**state, **{suite.key: now for suite in suites}})
    return 0


def hold_reason(suite: Suite, state: Mapping[str, float], root: Path, now: float) -> str | None:
    """该拦时返回原因（含改过的文件和定向命令），不该拦时返回 None。"""
    last = state.get(suite.key)
    if last is None or now - last > NO_CHANGE_SECONDS:
        return None
    changed = changed_files(root / suite.project, last, SMALL_CHANGE_FILES)
    ran = f"{suite.project} 的全量 {suite.kind} 在 {minutes(now - last)} 分钟前跑过"
    if not changed:
        return f"{ran}，之后 {suite.project}/ 下没有文件改动，结果不会变。"
    wide = any(WIDE_FILE.search(name) or "/" not in name for name in changed)
    if wide or now - last > RECENT_SECONDS or len(changed) > SMALL_CHANGE_FILES:
        return None
    listed = "\n".join(f"  {name}" for name in changed)
    commands = suggestions(suite, root, changed)
    return (
        f"{ran}，之后只改了 {len(changed)} 个文件：\n{listed}\n"
        f"先跑相关的（在 {suite.project}/ 下）：\n{commands}"
    )


def last_pass(
    event: dict[str, object], files: frozenset[str], root: Path, now: float
) -> float | None:
    """同一个代理在这件活里刚跑通过 files 时，返回那次的结束时间。"""
    transcript = transcript_of(event)
    if not files or transcript is None:
        return None
    history = commands_since(transcript, now - RECENT_SECONDS)
    return last_clean_pass(history, files, str(root), prompt=event.get("prompt_id"))


def repeat_message(count: int, seconds: float) -> str:
    return (
        f"已拦下：这 {count} 个测试文件 {minutes(seconds)} 分钟前刚跑过，都通过了。\n"
        "先把这件活剩下的改完，再一起跑一次，不要改一处跑一次；"
        "只改了注释、文档、文案的，不用再跑。\n"
        "已经全部写完、这就是交活前的最后一次：原样再发一次，会放行。"
    )


def blocked_message(reasons: list[str]) -> str:
    body = "\n\n".join(reasons)
    return (
        "已拦下：全量在一项工作收尾时跑一次，平时只跑和改动相关的测试。\n"
        f"{body}\n\n"
        "一项工作收尾、或环境变了（如刚启动 Docker）确实要重跑全量时，在命令里写上"
        f" {OVERRIDE_NAME}=1（Bash：{OVERRIDE_NAME}=1 <命令>；"
        f"PowerShell：$env:{OVERRIDE_NAME}=1; <命令>）。"
    )


def subagent_message(suites: Iterable[Suite]) -> str:
    listed = "、".join(f"{suite.project} 的 {suite.kind}" for suite in suites)
    return (
        f"已拦下：子代理不跑全量（{listed}）。\n"
        "只跑和自己改动相关的测试文件和检查，文件名写全，不用变量；"
        f"全量由主代理合并后统一跑一次，这里写 {OVERRIDE_NAME}=1 也不放行。"
    )


def minutes(seconds: float) -> int:
    return max(1, round(seconds / SECONDS_PER_MINUTE))


# ---------------------------------------------------------------- 改动


def changed_files(base: Path, since: float, limit: int) -> list[str]:
    """base 下修改时间晚于 since 的文件（相对路径，排序）；找到超过 limit 个就不再往下找。"""
    found: list[str] = []
    pending = [base]
    while pending and len(found) <= limit:
        for entry in _entries(pending.pop()):
            if entry.name in SKIP_DIRS or SKIP_FILE.search(entry.name):
                continue
            if entry.is_dir(follow_symlinks=False):
                pending.append(Path(entry.path))
            elif _mtime(entry) > since:
                found.append(Path(entry.path).relative_to(base).as_posix())
    return sorted(found)


def _entries(directory: Path) -> list[os.DirEntry[str]]:
    try:
        return list(os.scandir(directory))
    except OSError:
        return []


def _mtime(entry: os.DirEntry[str]) -> float:
    try:
        return entry.stat(follow_symlinks=False).st_mtime
    except OSError:
        return 0.0


# ---------------------------------------------------------------- 定向命令


def suggestions(suite: Suite, root: Path, changed: list[str]) -> str:
    if suite.project in JS_PROJECTS:
        lines = js_commands(suite.kind, changed)
    else:
        lines = python_commands(root / suite.project, changed)
    if not lines:
        return "  （没有能直接对应的测试文件：按改动挑相关的测试文件跑）"
    return "\n".join(f"  {line}" for line in lines)


def js_commands(kind: str, changed: list[str]) -> list[str]:
    tests = [name for name in changed if JS_TEST.search(name)]
    sources = [name for name in changed if JS_SOURCE.search(name) and name not in tests]
    if kind.startswith(TEST):
        return _command("pnpm exec vitest related --run", sources) + _command(
            "pnpm exec vitest run", tests
        )
    if kind == LINT:
        styles = [name for name in changed if STYLE.search(name)]
        return _command("pnpm exec eslint", tests + sources) + _command(
            "pnpm exec stylelint", styles
        )
    if kind == TYPECHECK:
        return [f"pnpm --filter ./{package} typecheck" for package in packages_of(changed)]
    return ["构建只在收尾跑一次；中途用相关测试和单包类型检查确认"]


def _command(prefix: str, files: list[str]) -> list[str]:
    return [f"{prefix} {' '.join(files)}"] if files else []


def packages_of(changed: Iterable[str]) -> list[str]:
    """改动所在的 pnpm 包目录（apps/admin、packages/shared）。"""
    packages: set[str] = set()
    for name in changed:
        parts = name.split("/")
        if len(parts) > PACKAGE_DEPTH and parts[0] in PACKAGE_ROOTS:
            packages.add("/".join(parts[:PACKAGE_DEPTH]))
    return sorted(packages)


def python_commands(project_dir: Path, changed: list[str]) -> list[str]:
    tests = related_tests(project_dir, changed)
    if not tests:
        return []
    shown = tests[:LIST_LIMIT]
    command = f"uv run pytest {' '.join(shown)}"
    more = len(tests) - len(shown)
    return [command, f"（另有 {more} 个相关测试文件）"] if more else [command]


def related_tests(project_dir: Path, changed: list[str]) -> list[str]:
    """改过的测试文件，加上 tests/ 下引用了改过模块的测试文件。"""
    tests = {name for name in changed if PYTHON_TEST.search(name)}
    modules = [module_name(name) for name in changed if name.endswith(".py") and name not in tests]
    if modules:
        tests |= tests_importing(project_dir, modules)
    return sorted(tests)


def module_name(rel: str) -> str:
    parts = rel.removesuffix(".py").split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def tests_importing(project_dir: Path, modules: list[str]) -> set[str]:
    patterns = [import_pattern(module) for module in modules]
    found: set[str] = set()
    for path in sorted((project_dir / "tests").rglob("test_*.py")):
        text = _read(path)
        if any(pattern.search(text) for pattern in patterns):
            found.add(path.relative_to(project_dir).as_posix())
    return found


def import_pattern(module: str) -> re.Pattern[str]:
    """引用 module 的写法：完整的点分路径，或 from 上级包 import（…）模块名。"""
    parent, _, leaf = module.rpartition(".")
    dotted = rf"\b{re.escape(module)}\b"
    if not parent:
        return re.compile(dotted)
    name = rf"\b{re.escape(leaf)}\b"
    imported = rf"from\s+{re.escape(parent)}\s+import\s+(\([^)]*{name}[^)]*\)|[^\n]*{name})"
    return re.compile(f"{dotted}|{imported}")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- 记录


def state_path(root: Path) -> Path:
    custom = os.environ.get(STATE_ENV)
    if custom:
        return Path(custom)
    digest = hashlib.sha256(os.path.normcase(str(root)).encode("utf-8")).hexdigest()
    return Path(tempfile.gettempdir()) / f"claude-full-check-{digest[:DIGEST_LENGTH]}.json"


def load_state(path: Path) -> dict[str, float]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {key: float(value) for key, value in data.items() if isinstance(value, int | float)}


def save_state(path: Path, state: Mapping[str, float]) -> None:
    """先写临时文件再替换：几个钩子同时写时不会留下半截 JSON。"""
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temp.write_text(json.dumps(dict(state), ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
