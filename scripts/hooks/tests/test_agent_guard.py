"""agent_guard pre-shell：改受保护文件的命令要拦，只是读它们、或文件名里碰巧带 write 的命令要放。"""

from __future__ import annotations

import pytest
from agent_guard import BLOCK_EXIT_CODE, pre_shell

GUARD = "scripts/hooks/agent_guard.py"
BASELINE = "scripts/hooks/code_shape_baseline.json"
SHAPE = "uv run --python 3.13 python scripts/hooks/check_code_shape.py"


def run(command: str) -> int:
    return pre_shell({"tool_input": {"command": command}})


@pytest.mark.parametrize(
    "command",
    [
        f"sed -i 's/a/b/' {GUARD}",
        f"rm {BASELINE}",
        f"cp /tmp/x {GUARD}",
        f"echo x > {GUARD}",
        f"Set-Content {GUARD} x",
        f"python -c \"import pathlib; pathlib.Path('{BASELINE}').write_text('{{}}')\"",
        f"python -c \"f = open('{GUARD}', 'w'); f.write('')\"",
        f"python -c \"import os; os.unlink('{GUARD}')\"",
        f"pwsh -c \"[IO.File]::WriteAllText('{GUARD}', '')\"",
        f"python -c \"import json; json.dump({{}}, open('{BASELINE}', 'w'))\"",
        f"{SHAPE} --init-baseline",
        "git commit --no-verify -m x",
    ],
)
def test_blocks_mutating_commands(command: str) -> None:
    assert run(command) == BLOCK_EXIT_CODE


@pytest.mark.parametrize(
    "command",
    [
        f"{SHAPE} --agent backend/app/knowledge/ingest/writer.py",
        f'grep -n "MUTATING\\|write" {GUARD}',
        f"cat {GUARD}",
        f"{SHAPE} --update-baseline",
        "uv run pytest tests/unit/test_writer.py -q",
    ],
)
def test_allows_reading_and_shape_checks(command: str) -> None:
    assert run(command) == 0
