"""Claude Code 项目钩子：限制智能体写出不合规的代码，并防止它放宽检查本身。

由 .claude/settings.json 调用，从标准输入读取钩子 JSON：
  post-edit  PostToolUse(Edit|Write)：Python 文件跑代码形状检查，前端文件跑 ESLint；
             不通过时以退出码 2 结束，错误经 stderr 交回给智能体继续修改。
  pre-shell  PreToolUse(Bash|PowerShell)：拦截改写检查脚本 / 基线 / lint 配置、
             重建基线、跳过 pre-commit 的命令。这一层只是减速带，CI 的基线收紧检查才是硬闸门。
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SHAPE_CHECKER = ROOT / "scripts" / "hooks" / "check_code_shape.py"
BLOCK_EXIT_CODE = 2
FRONTEND_PROJECTS = ("frontend", "store/web")
FRONTEND_SUFFIXES = frozenset({".ts", ".tsx", ".mts", ".cts", ".vue", ".js", ".mjs"})
FRONTEND_SKIP_PARTS = frozenset({"node_modules", "dist", "generated", "coverage"})

PROTECTED_NAMES = (
    "check_code_shape.py",
    "code_shape_rules.py",
    "code_shape_baseline.json",
    "eslint_code_shape.mjs",
    "eslint-suppressions.json",
    "agent_guard.py",
    ".claude/settings",
    ".claude\\settings",
    "eslint.config.mjs",
    ".pre-commit-config.yaml",
    ".github/workflows",
    ".github\\workflows",
)
MUTATING = re.compile(
    r"(sed\s+(-[a-z]*i|--in-place)|\btee\b|\brm\b|\bmv\b|\bcp\b|\btruncate\b|"
    r"set-content|add-content|out-file|remove-item|move-item|copy-item|rename-item|new-item|"
    # write 只认方法调用，免得 writer.py 这类文件名、grep 的关键词被误拦
    r"git\s+(checkout|restore|rm|mv)\b|(\.|::)write\w*\s*\(|\bunlink\b|"
    r"remove\(|rename\(|replace\(|dump\()",
    re.IGNORECASE,
)
REDIRECT_TO_PROTECTED = re.compile(
    r">{1,2}\s*[\"']?[^\s\"'|;&]*(" + "|".join(re.escape(n) for n in PROTECTED_NAMES) + ")",
    re.IGNORECASE,
)
BYPASS = re.compile(
    r"(--init-baseline|--suppress-all|--suppress-rule|--no-verify|"
    r"\bgit\s+commit\b[^|;&]*\s-n\b|\bSKIP=)",
    re.IGNORECASE,
)


def read_event() -> dict[str, object]:
    raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    data = json.loads(raw) if raw.strip() else {}
    return data if isinstance(data, dict) else {}


def tool_input(event: dict[str, object]) -> dict[str, object]:
    value = event.get("tool_input")
    return value if isinstance(value, dict) else {}


def block(message: str) -> int:
    sys.stderr.write(message.rstrip() + "\n")
    return BLOCK_EXIT_CODE


# ---------------------------------------------------------------- 编辑后检查


def rel_path(raw: str) -> pathlib.Path | None:
    path = pathlib.Path(raw)
    path = path if path.is_absolute() else ROOT / path
    try:
        return path.resolve().relative_to(ROOT)
    except ValueError:
        return None


def run(command: list[str], cwd: pathlib.Path) -> tuple[int, str]:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(  # noqa: S603
        command,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.returncode, f"{proc.stdout or ''}{proc.stderr or ''}".strip()


def check_python(rel: pathlib.Path) -> int:
    code, output = run([sys.executable, str(SHAPE_CHECKER), "--agent", rel.as_posix()], ROOT)
    return block(output) if code else 0


def frontend_project(rel: pathlib.Path) -> str | None:
    posix = rel.as_posix()
    if rel.suffix not in FRONTEND_SUFFIXES or FRONTEND_SKIP_PARTS.intersection(rel.parts):
        return None
    return next((p for p in FRONTEND_PROJECTS if posix.startswith(f"{p}/")), None)


def check_frontend(rel: pathlib.Path, project: str) -> int:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        return block("找不到 pnpm，无法运行 ESLint 检查前端文件。")
    command = [pnpm, "exec", "eslint", "--no-warn-ignored", str(ROOT / rel)]
    code, output = run(command, ROOT / project)
    return block(f"ESLint 未通过，请改代码，不要改规则：\n{output}") if code else 0


def post_edit(event: dict[str, object]) -> int:
    params = tool_input(event)
    raw = params.get("file_path") or params.get("notebook_path")
    rel = rel_path(raw) if isinstance(raw, str) else None
    if rel is None:
        return 0
    if rel.suffix == ".py":
        return check_python(rel)
    project = frontend_project(rel)
    return check_frontend(rel, project) if project else 0


# ---------------------------------------------------------------- 命令拦截


def touches_protected(command: str) -> bool:
    lowered = command.lower()
    return any(name.lower() in lowered for name in PROTECTED_NAMES)


def pre_shell(event: dict[str, object]) -> int:
    command = tool_input(event).get("command")
    if not isinstance(command, str):
        return 0
    if BYPASS.search(command):
        return block("不允许重建基线、新增 ESLint 抑制或跳过 pre-commit；这类操作只能由人执行。")
    if REDIRECT_TO_PROTECTED.search(command):
        return block("不允许写入代码检查脚本、基线或 lint 配置；这些只能由人修改。")
    if touches_protected(command) and MUTATING.search(command):
        return block("这条命令可能改动代码检查脚本、基线或 lint 配置；这些只能由人修改。")
    return 0


HANDLERS = {"post-edit": post_edit, "pre-shell": pre_shell}


def main(argv: list[str]) -> int:
    sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    handler = HANDLERS.get(argv[0]) if argv else None
    if handler is None:
        return block(f"用法：agent_guard.py {{{'|'.join(HANDLERS)}}}")
    try:
        return handler(read_event())
    except Exception as exc:  # 检查脚本自身出错时按拦截处理，不能静默放行
        return block(f"代码检查钩子自身出错，已按未通过处理，请让人排查：{exc!r}")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
