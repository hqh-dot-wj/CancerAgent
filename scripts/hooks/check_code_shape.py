"""代码形状检查：循环嵌套、查询函数里的写副作用、文件与函数体量、魔法值。

三个入口共用这一个脚本：Claude Code 编辑后钩子、pre-commit、CI。
自写规则在 code_shape_rules.py，结构类规则（复杂度、分支、参数、嵌套块、比较魔法值）调用 ruff。
存量问题记在 code_shape_baseline.json 里，只拦新增；基线只能减不能加。
确需例外时，在违规行或它的上一行写 `# shape: allow <规则> <原因>`，只能由人添加。

用法：
  check_code_shape.py [文件 ...]             检查指定文件（不给文件则检查全部）
  check_code_shape.py --all                  检查全部
  check_code_shape.py --agent 文件 ...        供智能体钩子调用，额外禁止新增豁免标记
  check_code_shape.py --init-baseline        首次生成基线（基线已存在时拒绝）
  check_code_shape.py --update-baseline      把已修好的条目从基线里删掉（只减不加）
  check_code_shape.py --ratchet-against REF  基线不得比 REF 版本更宽
"""

from __future__ import annotations

import argparse
import ast
import json
import pathlib
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator

from code_shape_rules import Span, Violation, check_source, collect_scopes, scope_at

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASELINE_PATH = ROOT / "scripts" / "hooks" / "code_shape_baseline.json"
BASELINE_REL = BASELINE_PATH.relative_to(ROOT).as_posix()
RUFF_PROJECT_DIR = ROOT / "backend"

SCAN_ROOTS = (
    "backend/app",
    "backend/worker",
    "backend/scripts",
    "backend/cli.py",
    "executor/app",
    "store/backend/app",
    "scripts",
)
SKIP_PARTS = frozenset({"generated", "migrations", "tests", "__pycache__", ".venv", "node_modules"})

RUFF_RULES = ("C901", "PLR0911", "PLR0912", "PLR0913", "PLR0915", "PLR0917", "PLR1702", "PLR2004")
RUFF_LIMITS = {
    "lint.mccabe.max-complexity": 10,
    "lint.pylint.max-branches": 10,
    "lint.pylint.max-statements": 40,
    "lint.pylint.max-args": 8,
    "lint.pylint.max-positional-args": 4,
    "lint.pylint.max-returns": 6,
    "lint.pylint.max-nested-blocks": 4,
}
RUFF_OK_EXIT_CODES = frozenset({0, 1})
ESLINT_SUPPRESSION_FILES = (
    "frontend/eslint-suppressions.json",
    "store/web/eslint-suppressions.json",
)
MARKER = re.compile(r"#\s*shape:\s*allow\s+([\w-]+)\s+\S")

Baseline = dict[str, dict[str, int]]


# ---------------------------------------------------------------- 文件收集


def to_rel(path: pathlib.Path) -> str | None:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return None


def is_target(rel: str) -> bool:
    if not rel.endswith(".py") or SKIP_PARTS.intersection(rel.split("/")):
        return False
    return any(rel == root or rel.startswith(f"{root}/") for root in SCAN_ROOTS)


def iter_all_files() -> Iterator[str]:
    for root in SCAN_ROOTS:
        base = ROOT / root
        candidates = [base] if base.is_file() else base.rglob("*.py")
        for path in candidates:
            rel = to_rel(path)
            if rel is not None and is_target(rel):
                yield rel


def normalize(raw_paths: Iterable[str]) -> list[str]:
    picked: set[str] = set()
    for raw in raw_paths:
        path = pathlib.Path(raw)
        rel = to_rel(path if path.is_absolute() else pathlib.Path.cwd() / path)
        if rel is not None and is_target(rel) and (ROOT / rel).is_file():
            picked.add(rel)
    return sorted(picked)


def read_text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- ruff 结构规则


def ruff_command(paths: list[str]) -> list[str]:
    command = ["uv", "run", "--directory", str(RUFF_PROJECT_DIR), "ruff", "check"]
    command += ["--isolated", "--preview", "--ignore-noqa", "--no-fix"]
    command += ["--output-format", "json", "--target-version", "py313"]
    command += ["--select", ",".join(RUFF_RULES)]
    for key, value in RUFF_LIMITS.items():
        command += ["--config", f"{key}={value}"]
    return [*command, "--", *(str(ROOT / p) for p in paths)]


def run_ruff(paths: list[str]) -> list[Violation]:
    if not paths:
        return []
    proc = subprocess.run(  # noqa: S603
        ruff_command(paths), capture_output=True, text=True, encoding="utf-8", check=False
    )
    if proc.returncode not in RUFF_OK_EXIT_CODES or not proc.stdout.strip():
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"ruff 运行失败（退出码 {proc.returncode}）")
    spans_cache: dict[str, list[Span]] = {}
    found: list[Violation] = []
    for item in json.loads(proc.stdout):
        rel = to_rel(pathlib.Path(item["filename"])) or item["filename"]
        if rel not in spans_cache:
            spans_cache[rel] = collect_scopes(ast.parse(read_text(rel)))
        line = int(item["location"]["row"])
        scope = scope_at(spans_cache[rel], line)
        found.append(Violation(rel, line, item["code"], scope, item["message"]))
    return found


# ---------------------------------------------------------------- 豁免标记


def markers_by_line(text: str) -> dict[int, set[str]]:
    marks: dict[int, set[str]] = defaultdict(set)
    for number, line in enumerate(text.splitlines(), start=1):
        for match in MARKER.finditer(line):
            marks[number].add(match.group(1))
    return marks


def drop_allowed(found: list[Violation]) -> list[Violation]:
    marks_cache: dict[str, dict[int, set[str]]] = {}
    kept: list[Violation] = []
    for v in found:
        if v.path not in marks_cache:
            marks_cache[v.path] = markers_by_line(read_text(v.path))
        marks = marks_cache[v.path]
        if v.rule not in marks.get(v.line, set()) | marks.get(v.line - 1, set()):
            kept.append(v)
    return kept


def git_text(spec: str) -> str | None:
    proc = subprocess.run(  # noqa: S603
        ["git", "-C", str(ROOT), "show", spec],  # noqa: S607
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return proc.stdout if proc.returncode == 0 else None


def count_markers(text: str) -> int:
    return sum(len(rules) for rules in markers_by_line(text).values())


def new_marker_violations(paths: list[str]) -> list[Violation]:
    found: list[Violation] = []
    for rel in paths:
        base = git_text(f":{rel}") or git_text(f"HEAD:{rel}") or ""
        if count_markers(read_text(rel)) > count_markers(base):
            message = "新增了 `# shape: allow` 豁免标记；豁免只能由人添加（加好后 git add）"
            found.append(Violation(rel, 1, "marker-added", "<file>", message))
    return found


# ---------------------------------------------------------------- 基线


def tally(found: Iterable[Violation]) -> Baseline:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for v in found:
        counts[v.path][v.key] += 1
    return {path: dict(sorted(c.items())) for path, c in sorted(counts.items())}


def total(entries: Baseline) -> int:
    return sum(sum(keys.values()) for keys in entries.values())


def parse_baseline(text: str) -> Baseline:
    data = json.loads(text)
    return {path: {k: int(n) for k, n in keys.items()} for path, keys in data["entries"].items()}


def load_baseline() -> Baseline:
    if not BASELINE_PATH.is_file():
        return {}
    return parse_baseline(BASELINE_PATH.read_text(encoding="utf-8"))


def save_baseline(entries: Baseline) -> None:
    payload = {
        "说明": "存量违规计数，只能减不能加。修好后运行 --update-baseline 缩小。",
        "entries": entries,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    BASELINE_PATH.write_text(text, encoding="utf-8")


def over_baseline(found: list[Violation], baseline: Baseline) -> list[Violation]:
    current = tally(found)
    return [v for v in found if current[v.path][v.key] > baseline.get(v.path, {}).get(v.key, 0)]


def widened_entries(old: Baseline, new: Baseline) -> list[str]:
    problems: list[str] = []
    for path, keys in new.items():
        for key, count in keys.items():
            before = old.get(path, {}).get(key, 0)
            if count > before:
                problems.append(f"{path} {key}: {before} -> {count}")
    return problems


def shrink(old: Baseline, current: Baseline) -> Baseline:
    shrunk: Baseline = {}
    for path, keys in old.items():
        now = current.get(path, {})
        kept = {k: min(n, now.get(k, 0)) for k, n in keys.items()}
        kept = {k: n for k, n in kept.items() if n}
        if kept:
            shrunk[path] = kept
    return shrunk


# ---------------------------------------------------------------- 命令


def collect(paths: list[str]) -> list[Violation]:
    found = [v for rel in paths for v in check_source(rel, read_text(rel))]
    return drop_allowed(found + run_ruff(paths))


def print_report(over: list[Violation], baseline: Baseline) -> None:
    current = tally(over)
    for v in sorted(over, key=lambda x: (x.path, x.line, x.rule)):
        allowed = baseline.get(v.path, {}).get(v.key, 0)
        note = ""
        if allowed:
            note = f"（{v.scope} 基线 {allowed} 处，现在 {current[v.path][v.key]} 处）"
        print(f"{v.path}:{v.line}: [{v.rule}] {v.message}{note}")
    print(f"\n代码形状检查未通过：{len(over)} 处。请改代码，不要改规则或基线。")


def cmd_check(paths: list[str], *, agent: bool) -> int:
    baseline = load_baseline()
    over = over_baseline(collect(paths), baseline)
    if agent:
        over += new_marker_violations(paths)
    if over:
        print_report(over, baseline)
        return 1
    return 0


def cmd_init_baseline() -> int:
    if BASELINE_PATH.exists():
        print(f"{BASELINE_REL} 已存在，拒绝覆盖。要重建请由人先删除它。")
        return 1
    entries = tally(collect(sorted(iter_all_files())))
    save_baseline(entries)
    print(f"已生成 {BASELINE_REL}：{len(entries)} 个文件，{total(entries)} 处存量违规。")
    return 0


def cmd_update_baseline() -> int:
    old = load_baseline()
    shrunk = shrink(old, tally(collect(sorted(iter_all_files()))))
    save_baseline(shrunk)
    print(f"基线已缩小 {total(old) - total(shrunk)} 处（只删不加）。")
    return 0


def parse_eslint_suppressions(text: str | None) -> Baseline:
    if not text:
        return {}
    data = json.loads(text)
    return {
        path: {rule: int(v["count"]) for rule, v in rules.items()} for path, rules in data.items()
    }


def widened_eslint_suppressions(ref: str) -> list[str]:
    problems: list[str] = []
    for rel in ESLINT_SUPPRESSION_FILES:
        current_path = ROOT / rel
        current = current_path.read_text(encoding="utf-8") if current_path.is_file() else None
        old = parse_eslint_suppressions(git_text(f"{ref}:{rel}"))
        problems += [
            f"{rel} -> {line}" for line in widened_entries(old, parse_eslint_suppressions(current))
        ]
    return problems


def cmd_ratchet(ref: str) -> int:
    old_text = git_text(f"{ref}:{BASELINE_REL}")
    if old_text is None:
        print(f"{ref} 上还没有基线文件，跳过基线收紧检查。")
        return 0
    problems = widened_entries(parse_baseline(old_text), load_baseline())
    problems += widened_eslint_suppressions(ref)
    for line in problems:
        print(f"基线变宽：{line}")
    return 1 if problems else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="代码形状检查")
    parser.add_argument("files", nargs="*")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--agent", action="store_true")
    parser.add_argument("--init-baseline", action="store_true")
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--ratchet-against", metavar="REF")
    return parser


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    args = build_parser().parse_args(argv)
    if args.init_baseline:
        return cmd_init_baseline()
    if args.update_baseline:
        return cmd_update_baseline()
    if args.ratchet_against:
        return cmd_ratchet(args.ratchet_against)
    use_all = args.all or not args.files
    paths = sorted(iter_all_files()) if use_all else normalize(args.files)
    return cmd_check(paths, agent=args.agent) if paths else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
