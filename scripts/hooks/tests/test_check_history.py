"""check_history：从执行记录里判断「同一个代理刚跑通过的测试又要跑」。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from check_history import commands_since, last_clean_pass, transcript_of

NOW = 1_800_000_000.0
MINUTE = 60
WINDOW = 30 * MINUTE
USERS = "uv run pytest tests/unit/test_users.py -q"
ROLES = "uv run pytest tests/unit/test_roles.py -q"
BOTH = "uv run pytest tests/unit/test_users.py tests/unit/test_roles.py -q"
USERS_FILE = "backend/tests/unit/test_users.py"
ROLES_FILE = "backend/tests/unit/test_roles.py"


class Transcript:
    """按 Claude Code 的格式写一份执行记录：一条命令是一行 tool_use 加一行 tool_result。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "session.jsonl"
        self.path.write_text("", encoding="utf-8")
        self.count = 0

    def ran(
        self, command: str, output: object, *, ago: float, prompt: str = "p1", error: bool = False
    ) -> None:
        self.count += 1
        use = {"type": "tool_use", "id": f"t{self.count}", "input": {"command": command}}
        result = {
            "type": "tool_result",
            "tool_use_id": f"t{self.count}",
            "content": output,
            "is_error": error,
        }
        self.add({"cwd": str(self.root / "backend"), "message": {"content": [use]}}, ago)
        self.add({"promptId": prompt, "message": {"content": [result]}}, ago)

    def add(self, item: Mapping[str, object], ago: float) -> None:
        when = datetime.fromtimestamp(NOW - ago * MINUTE, tz=UTC)
        stamp = when.isoformat().replace("+00:00", "Z")
        self.raw(json.dumps({"timestamp": stamp, **item}, ensure_ascii=False))

    def raw(self, line: str) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(f"{line}\n")

    def minutes_since_pass(self, *files: str) -> float | None:
        history = commands_since(self.path, NOW - WINDOW)
        passed = last_clean_pass(history, frozenset(files), str(self.root), prompt="p1")
        return None if passed is None else (NOW - passed) / MINUTE


@pytest.fixture
def log(tmp_path: Path) -> Transcript:
    return Transcript(tmp_path)


def test_finds_the_last_pass(log: Transcript) -> None:
    log.ran(USERS, "....\n12 passed in 1.02s", ago=20)
    log.ran("git status", "nothing to commit", ago=6)
    log.ran(USERS, [{"type": "text", "text": "\n12 passed (12)\n"}], ago=4)
    log.ran("uv run ruff check app", "Found 2 errors.", ago=2)
    assert log.minutes_since_pass(USERS_FILE) == 4


def test_every_file_must_have_passed(log: Transcript) -> None:
    log.ran(USERS, "12 passed in 1.02s", ago=9)
    assert log.minutes_since_pass(USERS_FILE, ROLES_FILE) is None
    log.ran(ROLES, "3 passed in 0.10s", ago=5)
    assert log.minutes_since_pass(USERS_FILE, ROLES_FILE) == 9


@pytest.mark.parametrize(
    ("output", "error"),
    [
        pytest.param("F...\n1 failed, 11 passed in 2.00s", False, id="failed"),
        pytest.param("ok\n11 passed, 1 error in 2.00s", False, id="error"),
        pytest.param("Tests  1 failed | 4 passed (5)", False, id="vitest-failed"),
        pytest.param("12 passed in 1.02s", True, id="exit-code"),
        pytest.param("Command running in background with ID: b1", False, id="unknown"),
        pytest.param("no tests ran in 0.01s", False, id="nothing-ran"),
        pytest.param("PreToolUse:Bash hook error: 已拦下：刚跑过", True, id="held"),
    ],
)
def test_latest_run_was_not_a_clean_pass(log: Transcript, output: str, error: bool) -> None:
    log.ran(USERS, "12 passed in 1.02s", ago=9)
    log.ran(BOTH, output, ago=3, error=error)
    assert log.minutes_since_pass(USERS_FILE) is None


def test_other_work_and_old_runs_do_not_count(log: Transcript) -> None:
    log.ran(USERS, "12 passed in 1.02s", ago=40)
    assert log.minutes_since_pass(USERS_FILE) is None  # 超过时间窗
    log.ran(USERS, "12 passed in 1.02s", ago=5, prompt="p0")
    assert log.minutes_since_pass(USERS_FILE) is None  # 用户又发了一条消息，是另一件活


def test_file_covers_its_cases_but_not_the_reverse(log: Transcript) -> None:
    log.ran(f"{USERS}::test_a".replace(" -q::test_a", "::test_a"), "1 passed in 0.1s", ago=8)
    assert log.minutes_since_pass(USERS_FILE) is None
    assert log.minutes_since_pass(f"{USERS_FILE}::test_a") == 8
    log.ran(USERS, "12 passed in 1.02s", ago=2)
    assert log.minutes_since_pass(f"{USERS_FILE}::test_b") == 2


def test_unreadable_lines_are_skipped(log: Transcript, tmp_path: Path) -> None:
    log.ran(USERS, "12 passed in 1.02s", ago=5)
    log.raw('{"type": "tool_result", "truncated')
    log.raw('["tool_use"]')
    log.raw('{"message": {"content": "\\"tool_use\\""}, "timestamp": "昨天"}')
    assert log.minutes_since_pass(USERS_FILE) == 5
    assert list(commands_since(tmp_path / "missing.jsonl", 0)) == []


def test_transcript_path_per_agent() -> None:
    main = Path("logs/s1.jsonl")
    event: dict[str, object] = {"transcript_path": str(main)}
    assert transcript_of(event) == main
    assert transcript_of({**event, "agent_id": "a7"}) == Path("logs/s1/subagents/agent-a7.jsonl")
    own = "logs/s1/subagents/agent-a7.jsonl"
    assert transcript_of({"transcript_path": own, "agent_id": "a7"}) == Path(own)
    assert transcript_of({}) is None
