"""full_check_guard：全量检查什么时候拦、什么时候放，拦下时给出哪些定向命令。"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from full_check_guard import RECENT_SECONDS, SMALL_CHANGE_FILES, pre_shell

START = 1_000_000.0
MINUTE = 60.0
HELD = 2


class Repo:
    """临时目录里的假仓库：文件修改时间默认早于 START，改动用 touch 指定时间。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.state = root / "state.json"

    def touch(self, rel: str, text: str = "", *, at: float = START - MINUTE) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (at, at))

    def run(
        self, command: str, cwd: str, now: float, *, agent: str = "", transcript: Path | None = None
    ) -> int:
        event: dict[str, object] = {
            "cwd": str(self.root / cwd),
            "tool_input": {"command": command},
            **({"agent_id": agent} if agent else {}),
            **({"transcript_path": str(transcript)} if transcript else {}),
        }
        return pre_shell(event, root=self.root, state_file=self.state, now=now)

    def recorded(self) -> dict[str, float]:
        data: dict[str, float] = json.loads(self.state.read_text(encoding="utf-8"))
        return data


def record(log: Path, repo: Repo, command: str, output: str, at: float) -> None:
    """往执行记录里加一条命令和它的结果。"""
    use = {"type": "tool_use", "id": str(at), "input": {"command": command}}
    result = {"type": "tool_result", "tool_use_id": str(at), "content": output}
    base = {"timestamp": datetime.fromtimestamp(at, tz=UTC).isoformat()}
    with log.open("a", encoding="utf-8") as handle:
        for block in (use, result):
            item = {**base, "cwd": str(repo.root / "backend"), "message": {"content": [block]}}
            handle.write(f"{json.dumps(item, ensure_ascii=False)}\n")


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path)
    repo.touch("frontend/package.json", "{}")
    repo.touch("frontend/apps/admin/src/a.ts")
    repo.touch("frontend/apps/admin/src/a.test.ts")
    repo.touch("backend/pyproject.toml")
    repo.touch("backend/app/iam/users.py")
    repo.touch("backend/tests/unit/test_users.py", "from app.iam.users import create\n")
    repo.touch("backend/tests/unit/test_other.py", "import os\n")
    return repo


def test_first_full_run_passes_and_is_recorded(repo: Repo) -> None:
    assert repo.run("pnpm test", "frontend", START) == 0
    assert repo.recorded() == {"frontend|test": START}


def test_rerun_without_changes_is_held(repo: Repo, capsys: pytest.CaptureFixture[str]) -> None:
    repo.run("pnpm test", "frontend", START)
    assert repo.run("pnpm test", "frontend", START + MINUTE) == HELD
    message = capsys.readouterr().err
    assert "没有文件改动" in message
    assert "AGENT_FULL_CHECK=1" in message


def test_small_change_is_held_with_targeted_commands(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    repo.run("pnpm test", "frontend", START)
    repo.touch("frontend/apps/admin/src/a.ts", at=START + MINUTE)
    repo.touch("frontend/apps/admin/src/a.test.ts", at=START + MINUTE)
    assert repo.run("pnpm test", "frontend", START + 2 * MINUTE) == HELD
    message = capsys.readouterr().err
    assert "只改了 2 个文件" in message
    assert "pnpm exec vitest related --run apps/admin/src/a.ts" in message
    assert "pnpm exec vitest run apps/admin/src/a.test.ts" in message


def test_override_passes_and_records(repo: Repo) -> None:
    repo.run("pnpm test", "frontend", START)
    assert repo.run("AGENT_FULL_CHECK=1 pnpm test", "frontend", START + MINUTE) == 0
    assert repo.recorded() == {"frontend|test": START + MINUTE}


def test_small_change_after_recent_window_passes(repo: Repo) -> None:
    repo.run("pnpm test", "frontend", START)
    repo.touch("frontend/apps/admin/src/a.ts", at=START + MINUTE)
    assert repo.run("pnpm test", "frontend", START + RECENT_SECONDS + MINUTE) == 0


def test_many_changes_pass(repo: Repo) -> None:
    repo.run("pnpm test", "frontend", START)
    for index in range(SMALL_CHANGE_FILES + 1):
        repo.touch(f"frontend/apps/admin/src/b{index}.ts", at=START + MINUTE)
    assert repo.run("pnpm test", "frontend", START + 2 * MINUTE) == 0


def test_config_change_passes(repo: Repo) -> None:
    repo.run("pnpm test", "frontend", START)
    repo.touch("frontend/package.json", "{}", at=START + MINUTE)
    assert repo.run("pnpm test", "frontend", START + 2 * MINUTE) == 0


def test_python_suggests_tests_importing_changed_module(
    repo: Repo, capsys: pytest.CaptureFixture[str]
) -> None:
    assert repo.run("uv run pytest", "backend", START) == 0
    repo.touch("backend/app/iam/users.py", at=START + MINUTE)
    assert repo.run("uv run pytest", "backend", START + 2 * MINUTE) == HELD
    message = capsys.readouterr().err
    assert "uv run pytest tests/unit/test_users.py" in message
    assert "test_other.py" not in message


def test_make_target_passes_when_any_suite_is_due(repo: Repo) -> None:
    repo.run("pnpm test", "frontend", START)
    assert repo.run("make check-frontend", "", START + MINUTE) == 0
    assert set(repo.recorded()) == {
        "frontend|build",
        "frontend|lint",
        "frontend|test",
        "frontend|typecheck",
    }


def test_unrelated_command_leaves_state_alone(repo: Repo) -> None:
    assert repo.run("uv run pytest tests/unit/test_users.py", "backend", START) == 0
    assert not repo.state.exists()


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        pytest.param("pnpm test", "frontend", id="first-run"),
        pytest.param("AGENT_FULL_CHECK=1 pnpm test", "frontend", id="override"),
        pytest.param("pnpm typecheck", "frontend", id="all-packages-typecheck"),
        pytest.param("AGENT_FULL_CHECK=1 pnpm build", "store/web", id="build"),
        pytest.param("uv run pytest tests/unit", "backend", id="whole-category"),
        pytest.param("uv run pytest -m integration", "backend", id="marker"),
        pytest.param("make check-store", "", id="make"),
    ],
)
def test_subagent_never_runs_full_checks(
    repo: Repo, capsys: pytest.CaptureFixture[str], command: str, cwd: str
) -> None:
    assert repo.run(command, cwd, START, agent="a1") == HELD
    assert "子代理不跑全量" in capsys.readouterr().err
    assert not repo.state.exists()  # 没跑成，不算跑过


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        pytest.param("uv run pytest tests/unit/test_users.py", "backend", id="pytest-file"),
        pytest.param("uv run pytest tests/unit/toolhub", "backend", id="module-folder"),
        pytest.param("pnpm exec vitest run apps/a.test.ts", "frontend", id="vitest-file"),
        pytest.param("pnpm --filter admin typecheck", "frontend", id="one-package"),
        pytest.param("pnpm typecheck", "store/web", id="single-package-project"),
    ],
)
def test_subagent_runs_targeted_checks(repo: Repo, command: str, cwd: str) -> None:
    assert repo.run(command, cwd, START, agent="a1") == 0


def test_repeat_of_passed_tests_is_held_once(
    repo: Repo, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "session.jsonl"
    command = "uv run pytest tests/unit/test_users.py"
    assert repo.run(command, "backend", START, transcript=log) == 0  # 还没有记录
    record(log, repo, command, "3 passed in 0.10s", START)
    later = START + 5 * MINUTE
    assert repo.run(command, "backend", later, transcript=log) == HELD
    assert "1 个测试文件 5 分钟前刚跑过" in capsys.readouterr().err
    assert repo.run(command, "backend", later, transcript=log, agent="a1") == 0  # 别的代理
    record(log, repo, command, "已拦下：刚跑过", later)
    assert repo.run(command, "backend", later, transcript=log) == 0  # 原样再发一次
    assert not repo.state.exists()


def test_corrupt_state_is_ignored(repo: Repo) -> None:
    repo.state.write_text("not json", encoding="utf-8")
    assert repo.run("pnpm test", "frontend", START) == 0
