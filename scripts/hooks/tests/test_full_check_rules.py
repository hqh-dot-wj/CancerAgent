"""full_check_rules：哪些命令算全量检查，哪些是定向运行或只是提到了命令。"""

from __future__ import annotations

import os

import pytest
from full_check_rules import full_runs, is_overridden, targeted_files

ROOT = os.path.abspath(os.sep + "repo")  # Windows 上是 <当前盘>:\repo
BACKEND_UNIT = "backend|pytest -m unit or security or contract"
FRONTEND_ALL = ["frontend|build", "frontend|lint", "frontend|test", "frontend|typecheck"]
STORE_ALL = [
    "store/backend|pytest",
    "store/web|build",
    "store/web|lint",
    "store/web|test",
    "store/web|typecheck",
]


def keys(command: str, cwd: str = "") -> list[str]:
    return [suite.key for suite in full_runs(command, os.path.join(ROOT, cwd), ROOT)]


@pytest.mark.parametrize(
    ("command", "cwd", "expected"),
    [
        pytest.param("pnpm test", "frontend", ["frontend|test"], id="pnpm-test"),
        pytest.param(
            "pnpm --dir frontend test 2>&1 | tail -5", "", ["frontend|test"], id="pnpm-dir"
        ),
        pytest.param(
            "cd frontend && pnpm exec vitest run", "", ["frontend|test"], id="cd-then-vitest"
        ),
        pytest.param(
            "Set-Location frontend; npx vitest run --project admin",
            "",
            ["frontend|test --project admin"],
            id="powershell-cd-project",
        ),
        pytest.param(
            "AGENT_FULL_CHECK=1 pnpm test", "frontend", ["frontend|test"], id="override-prefix"
        ),
        pytest.param("pnpm typecheck", "frontend", ["frontend|typecheck"], id="typecheck"),
        pytest.param("pnpm -r build", "frontend/apps/admin", ["frontend|build"], id="recursive"),
        pytest.param("pnpm lint", "frontend", ["frontend|lint"], id="lint"),
        pytest.param(
            "pnpm exec eslint --max-warnings 0 .", "frontend", ["frontend|lint"], id="eslint-dot"
        ),
        pytest.param(
            'uv run --directory backend pytest -m "unit or security or contract" -q',
            "",
            [BACKEND_UNIT],
            id="pytest-unit",
        ),
        pytest.param(
            "PYTHONIOENCODING=utf-8 timeout 300 uv run pytest -m integration -p no:randomly"
            " 2>&1 | tail -3",
            "backend",
            ["backend|pytest -m integration"],
            id="pytest-integration",
        ),
        pytest.param("uv run -m pytest tests", "backend", ["backend|pytest"], id="default-dir"),
        pytest.param(
            ".venv/Scripts/python.exe -X utf8 -m pytest tests/unit",
            "backend",
            ["backend|pytest tests/unit"],
            id="python-m-pytest",
        ),
        pytest.param("make check-backend", "", [BACKEND_UNIT], id="make-backend"),
        pytest.param("make check-frontend", "", FRONTEND_ALL, id="make-frontend"),
        pytest.param("make check-store", "", STORE_ALL, id="make-store"),
        pytest.param(
            "pwsh -File scripts/check.ps1 -Target frontend", "", FRONTEND_ALL, id="check-ps1"
        ),
        pytest.param('bash -c "cd backend && uv run pytest"', "", ["backend|pytest"], id="bash-c"),
        pytest.param(
            "cd frontend\npnpm lint\npnpm exec vitest run",
            "",
            ["frontend|lint", "frontend|test"],
            id="multi-line",
        ),
    ],
)
def test_full_runs(command: str, cwd: str, expected: list[str]) -> None:
    assert keys(command, cwd) == expected


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        pytest.param("pnpm exec vitest run apps/admin/src/a.test.ts", "frontend", id="file"),
        pytest.param("pnpm exec vitest related --run apps/admin/src/a.ts", "frontend", id="rel"),
        pytest.param("pnpm test -- apps/admin/src/a.test.ts", "frontend", id="script-file"),
        pytest.param("pnpm exec vitest run -t 'collapses'", "frontend", id="name-filter"),
        pytest.param("pnpm --filter @agent-platform/admin typecheck", "frontend", id="filter"),
        pytest.param("pnpm typecheck", "frontend/apps/admin", id="single-package"),
        pytest.param("pnpm exec eslint apps/admin/src/a.vue", "frontend", id="eslint-file"),
        pytest.param("uv run pytest tests/unit/test_a.py -q", "backend", id="pytest-file"),
        pytest.param("uv run pytest tests/unit/test_a.py::test_b", "backend", id="pytest-node"),
        pytest.param("uv run pytest -k disable", "backend", id="pytest-k"),
        pytest.param("uv run pytest --lf", "backend", id="pytest-lf"),
        pytest.param("uv run pytest", "", id="unknown-project"),
        pytest.param("uv run ruff check . && uv run mypy app", "backend", id="other-tools"),
        pytest.param('grep -n "pnpm test" Makefile', "frontend", id="grep"),
        pytest.param("echo uv run pytest", "backend", id="echo"),
        pytest.param("python - <<'EOF'\npnpm test\nEOF", "frontend", id="heredoc"),
        pytest.param("$s = @'\npnpm test\n'@", "frontend", id="here-string"),
        pytest.param('git commit -m "fix\n\npnpm test"', "frontend", id="quoted-newline"),
        pytest.param("pnpm install", "frontend", id="install"),
        pytest.param("python scripts/export_openapi.py", "backend", id="python-script"),
        pytest.param("echo 'unclosed", "frontend", id="unbalanced-quote"),
    ],
)
def test_targeted_or_unrelated(command: str, cwd: str) -> None:
    assert keys(command, cwd) == []


@pytest.mark.parametrize(
    ("command", "cwd", "expected"),
    [
        pytest.param(
            "uv run ruff check app; uv run pytest tests/unit/test_a.py tests/b_test.py | tail -3",
            "backend",
            {"backend/tests/unit/test_a.py", "backend/tests/b_test.py"},
            id="pytest-files",
        ),
        pytest.param(
            "uv run --directory store/backend pytest ./tests/unit/test_a.py::test_b",
            "",
            {"store/backend/tests/unit/test_a.py::test_b"},
            id="pytest-case",
        ),
        pytest.param(
            "cd frontend && pnpm exec vitest run apps/a.test.ts; pnpm test -- packages/b.test.ts",
            "",
            {"frontend/apps/a.test.ts", "frontend/packages/b.test.ts"},
            id="vitest-files",
        ),
        pytest.param("uv run pytest tests/unit/test_a.py -k name", "backend", set(), id="-k"),
        pytest.param("pnpm exec vitest run a.test.ts -t name", "frontend", set(), id="-t"),
        pytest.param("pnpm exec vitest related --run src/a.ts", "store/web", set(), id="related"),
        pytest.param("uv run pytest tests/unit", "backend", set(), id="folder"),
        pytest.param("uv run pytest ../../other/test_a.py", "backend", set(), id="outside"),
        pytest.param("git diff tests/unit/test_a.py", "backend", set(), id="not-a-run"),
    ],
)
def test_targeted_files(command: str, cwd: str, expected: set[str]) -> None:
    assert targeted_files(command, os.path.join(ROOT, cwd), ROOT) == expected


@pytest.mark.skipif(os.name != "nt", reason="Git Bash 的 /c/… 写法只在 Windows 上出现")
def test_git_bash_absolute_cd() -> None:
    drive = ROOT[0].lower()
    assert keys(f"cd /{drive}/repo/backend && uv run pytest") == ["backend|pytest"]


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("AGENT_FULL_CHECK=1 pnpm test", True),
        ("$env:AGENT_FULL_CHECK=1; pnpm test", True),
        ("$env:AGENT_FULL_CHECK = '1'; pnpm test", True),
        ("AGENT_FULL_CHECK=0 pnpm test", False),
        ("pnpm test", False),
    ],
)
def test_override(command: str, expected: bool) -> None:
    assert is_overridden(command) is expected
