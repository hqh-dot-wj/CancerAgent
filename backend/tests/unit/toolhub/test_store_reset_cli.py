"""cli.py store reset-trust 的确认和退出码（docs/design/store-v1.md 5.5）。

清掉什么、清完怎么同步，见 tests/integration/test_toolhub_store_sync_pg.py。
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from pydantic import ValidationError

import cli
from app.core.config import Settings
from app.toolhub.store_client import reset

pytestmark = pytest.mark.unit


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch, test_settings: Settings) -> list[Settings]:
    """真的去清的时候记一笔，不连数据库。"""
    calls: list[Settings] = []

    async def fake(settings: Settings) -> None:
        calls.append(settings)

    monkeypatch.setattr(reset, "get_settings", lambda: test_settings)
    monkeypatch.setattr(reset, "_run", fake)
    return calls


def _no_terminal(_prompt: str) -> str:
    raise EOFError


@pytest.mark.parametrize("answer", ["y", "Y", " yes "])
def test_runs_after_a_yes(
    answer: str, runs: list[Settings], capsys: pytest.CaptureFixture[str]
) -> None:
    """确认之前先说清楚会清掉什么、之前不能做什么。"""
    prompts: list[str] = []

    def reader(prompt: str) -> str:
        assert "同步成功之前不能安装和升级" in capsys.readouterr().out
        prompts.append(prompt)
        return answer

    assert reset.run_reset_trust(assume_yes=False, reader=reader) == 0
    assert (len(runs), len(prompts)) == (1, 1)
    assert capsys.readouterr().out == "已清掉信任的元数据\n"


@pytest.mark.parametrize(
    "reader",
    [lambda _: "", lambda _: "n", lambda _: "yep", _no_terminal],
    ids=["enter", "no", "typo", "no-terminal"],
)
def test_anything_else_cancels(
    reader: Callable[[str], str], runs: list[Settings], capsys: pytest.CaptureFixture[str]
) -> None:
    assert reset.run_reset_trust(assume_yes=False, reader=reader) == 1
    assert runs == []
    assert capsys.readouterr().out.endswith("已取消\n")


def test_yes_flag_skips_the_question(runs: list[Settings]) -> None:
    assert cli.main(["store", "reset-trust", "--yes"]) == 0
    assert len(runs) == 1


def test_command_asks_by_default(runs: list[Settings], monkeypatch: pytest.MonkeyPatch) -> None:
    """不带 --yes 时一定要确认：命令行把参数原样传下去。"""
    asked: list[bool] = []

    def fake(*, assume_yes: bool) -> int:
        asked.append(assume_yes)
        return 1

    monkeypatch.setattr(cli, "run_reset_trust", fake)
    assert cli.main(["store", "reset-trust"]) == 1
    assert (asked, runs) == ([False], [])


def test_incomplete_settings_stop_before_asking(
    runs: list[Settings], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> Settings:
        raise ValidationError.from_exception_data("Settings", [])

    monkeypatch.setattr(reset, "get_settings", broken)
    assert reset.run_reset_trust(assume_yes=False, reader=_no_terminal) == 1
    out, err = capsys.readouterr()
    assert (out, runs) == ("", [])
    assert "环境配置不完整" in err


def test_subcommand_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["store"])
    assert exc.value.code == 2
    assert "store_command" in capsys.readouterr().err
