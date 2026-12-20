"""cli.py 的账号命令：参数解析、初始密码只打印一次到标准输出、失败时不打印密码。

数据库与 Redis 不连：execute_account_command 换成替身（它在真实 PostgreSQL 上的行为见集成测试）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

import cli
from app.core.config import Settings
from app.iam.bootstrap import BootstrapError
from app.iam.ports import UserRecord, UserStatus

pytestmark = pytest.mark.unit

INITIAL = "Abcd-Efgh-Jkmn-Pqrs"


def make_user(username: str, *, status: UserStatus = UserStatus.ACTIVE) -> UserRecord:
    now = datetime.now(UTC)
    return UserRecord(
        id=f"usr_{username}",
        username=username,
        display_name=username,
        email=None,
        status=status,
        password_hash="$argon2id$stub",
        must_change_password=True,
        failed_login_count=0,
        locked_until=None,
        last_login_at=None,
        last_login_ip=None,
        source="local",
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, test_settings: Settings) -> list[dict[str, Any]]:
    recorded: list[dict[str, Any]] = []

    async def fake_execute(command: str, **kwargs: Any) -> tuple[UserRecord, str]:
        recorded.append({"command": command, **kwargs})
        status = UserStatus.DISABLED if kwargs["username"] == "disabled" else UserStatus.ACTIVE
        return make_user(kwargs["username"], status=status), INITIAL

    monkeypatch.setattr(cli, "get_settings", lambda: test_settings)
    monkeypatch.setattr(cli, "execute_account_command", fake_execute)
    return recorded


def test_create_superadmin_prints_initial_password_once(
    calls: list[dict[str, Any]], capsys: pytest.CaptureFixture[str], test_settings: Settings
) -> None:
    code = cli.main(["create-superadmin", "--username", "root", "--display-name", "超级管理员"])
    out, err = capsys.readouterr()
    assert (code, err) == (0, "")
    assert out.count(INITIAL) == 1
    assert "root" in out
    [call] = calls
    assert call["command"] == "create-superadmin"
    assert (call["username"], call["display_name"]) == ("root", "超级管理员")
    assert call["min_length"] == test_settings.password_min_length


def test_reset_password_warns_when_account_is_disabled(
    calls: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["reset-password", "--username", "disabled"]) == 0
    out, err = capsys.readouterr()
    assert out.count(INITIAL) == 1
    assert "已停用" in err
    [call] = calls
    assert (call["command"], call["display_name"]) == ("reset-password", None)


def test_business_error_exits_nonzero_without_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], test_settings: Settings
) -> None:
    async def failing(command: str, **kwargs: Any) -> tuple[UserRecord, str]:
        raise BootstrapError("用户名已存在：root")

    monkeypatch.setattr(cli, "get_settings", lambda: test_settings)
    monkeypatch.setattr(cli, "execute_account_command", failing)
    assert cli.main(["create-superadmin", "--username", "root"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "用户名已存在：root" in err


def test_missing_configuration_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> Settings:
        raise ValidationError.from_exception_data("Settings", [])

    monkeypatch.setattr(cli, "get_settings", broken)
    assert cli.main(["reset-password", "--username", "alice"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "环境配置不完整" in err


@pytest.mark.parametrize("argv", [["create-superadmin"], ["reset-password"]])
def test_username_is_required(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    assert "--username" in capsys.readouterr().err
