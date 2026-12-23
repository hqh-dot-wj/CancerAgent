"""账号的运维命令（docs/design/store-v1.md 4.2）：链接只打印到标准输出，操作人是系统。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator

import pytest
from sqlalchemy import func, select

from app.accounts.tables import StoreAccountTable
from app.cli import main
from app.config import get_settings
from app.enums import ActiveStatus
from tests.conftest import StoreApi
from tests.support.accounts import add_member, add_publisher, add_staff
from tests.support.audits import audit_rows

pytestmark = pytest.mark.integration
SECRET_KEY = "test-secret-value-01-test-secret-value-01"
CREATE = ("accounts", "create-staff", "--email", "Admin@Store.test", "--name", "管理员")


@pytest.fixture(autouse=True)
def _environment(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("STORE_DATABASE_URL", pg_url)
    monkeypatch.setenv("STORE_SESSION_SECRET_KEY", SECRET_KEY)
    monkeypatch.setenv("STORE_WEB_BASE_URL", "https://store.example.test/")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _run(*argv: str) -> int:
    """命令自己起事件循环，放到线程里跑。"""
    return await asyncio.to_thread(main, list(argv))


async def test_create_staff_prints_a_setup_link_that_works(
    api: StoreApi, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert await _run(*CREATE, "--role", "admin") == 0
    out, err = capsys.readouterr()
    url = out.splitlines()[-1]
    prefix, _, token = url.rpartition("/")
    assert prefix == "https://store.example.test/links"
    assert "设置密码" in out.splitlines()[0]
    assert token not in err
    assert token not in caplog.text

    info = (await api.anonymous().get(f"/account-links/{token}")).json()
    assert (info["email"], info["display_name"]) == ("admin@store.test", "管理员")
    assert (info["purpose"], info["totp"]) == ("setup", "setup")

    created, linked = await audit_rows(api.db)
    assert (created.action, linked.action) == ("account.create", "account.link")
    assert {(row.actor_id, row.outcome) for row in (created, linked)} == {("system", "success")}
    assert created.summary == {"email": "admin@store.test", "role": "admin"}
    assert linked.summary == {"purpose": "setup", "resets_totp": False}
    assert created.target_id == linked.target_id


async def test_reset_link_works_for_publisher_accounts(
    api: StoreApi, capsys: pytest.CaptureFixture[str]
) -> None:
    async with api.db() as session, session.begin():
        owner = await add_member(session, await add_publisher(session))
        owner.password_hash = "test-hash"
        owner.status = ActiveStatus.DISABLED.value
    assert await _run("accounts", "reset-link", "--email", owner.email) == 0
    out, err = capsys.readouterr()
    assert "重置密码" in out
    assert "两步验证" not in out
    assert "停用着" in err
    (event,) = await audit_rows(api.db)
    assert (event.action, event.target_id) == ("account.link", owner.id)
    assert event.summary == {"purpose": "reset", "resets_totp": False}


async def test_reset_totp_is_spelled_out_and_audited(
    api: StoreApi, capsys: pytest.CaptureFixture[str]
) -> None:
    """--reset-totp：打印的那句写明两步验证也要重新绑定，打开链接是绑定新的验证器。"""
    async with api.db() as session, session.begin():
        staff = await add_staff(session)
        staff.password_hash = "test-hash"
    assert await _run("accounts", "reset-link", "--email", staff.email, "--reset-totp") == 0
    notice, url = capsys.readouterr().out.splitlines()
    assert "重置密码" in notice
    assert "两步验证也要重新绑定" in notice
    info = (await api.anonymous().get(f"/account-links/{url.rpartition('/')[2]}")).json()
    assert (info["purpose"], info["totp"]) == ("reset", "setup")
    (event,) = await audit_rows(api.db)
    assert (event.action, event.actor_id) == ("account.link", "system")
    assert event.summary == {"purpose": "reset", "resets_totp": True}


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("accounts", "reset-link", "--email", "nobody@store.test"), "账号不存在"),
        (("accounts", "reset-link", "--email", "nobody"), "email"),
        (
            (
                "accounts",
                "create-staff",
                "--email",
                "a@store.test",
                "--name",
                " ",
                "--role",
                "admin",
            ),
            "name：",
        ),
    ],
)
async def test_errors_go_to_stderr_with_exit_code_1(
    api: StoreApi, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], message: str
) -> None:
    assert await _run(*argv) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert message in err
    assert await audit_rows(api.db) == []


async def test_existing_email_is_refused_and_unchanged(
    api: StoreApi, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await _run(*CREATE, "--role", "reviewer") == 0
    capsys.readouterr()
    assert await _run(*CREATE, "--role", "admin") == 1
    out, err = capsys.readouterr()
    assert (out, "已经有账号" in err) == ("", True)
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(StoreAccountTable)) == 1
        assert await session.scalar(select(StoreAccountTable.staff_role)) == "reviewer"


async def test_bad_settings_do_not_print_the_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STORE_SESSION_SECRET_KEY", "test-short-value")
    assert await _run("accounts", "reset-link", "--email", "a@store.test") == 1
    out, err = capsys.readouterr()
    assert "STORE_SESSION_SECRET_KEY" in err
    assert "test-short-value" not in out + err


def test_role_is_limited_to_staff_roles(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main([*CREATE, "--role", "owner"])
    assert "invalid choice" in capsys.readouterr().err
