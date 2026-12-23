"""账号的运维命令（docs/design/store-v1.md 4.2）。

- accounts create-staff：建仓库人员的账号，打印设置密码的链接；
- accounts reset-link：给任意账号生成重置密码的链接，以前没用过的作废。验证器丢了的加
  --reset-totp，设好新密码时旧的两步验证一起作废。

链接等于账号本身，只打印到标准输出，不写日志；提示和错误写到标准错误。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounts.links import IssuedLink
from app.accounts.management import create_staff, reset_link
from app.config import StoreSettings, get_settings, settings_problem
from app.database import StoreDatabaseManager
from app.enums import LinkPurpose, StaffRole
from app.errors import StoreError
from app.schemas import DisplayName, Email

PURPOSE_LABELS = {LinkPurpose.SETUP: "设置密码", LinkPurpose.RESET: "重置密码"}

type Action = Callable[[AsyncSession, StoreSettings], Awaitable[IssuedLink]]


class StaffInput(BaseModel):
    email: Email
    name: DisplayName
    role: StaffRole


class ResetInput(BaseModel):
    email: Email


async def _run(action: Action) -> IssuedLink:
    """一条命令一个事务。返回时已经提交，打印出去的链接一定能用。"""
    settings = get_settings()
    database = StoreDatabaseManager(settings)
    try:
        async with database.session_factory() as session, session.begin():
            return await action(session, settings)
    finally:
        await database.dispose()


def _print_link(link: IssuedLink) -> None:
    deadline = link.expires_at.astimezone().strftime("%Y-%m-%d %H:%M")
    rebind = "两步验证也要重新绑定，" if link.resets_totp else ""
    print(f"{PURPOSE_LABELS[link.purpose]}的链接，{rebind}只能用一次，{deadline} 前有效：")
    print(link.url)
    if link.account_disabled:
        print("这个账号停用着，启用以后链接才能用", file=sys.stderr)


def _execute(make_action: Callable[[], Action]) -> int:
    try:
        # psycopg 的 async 在 Windows 上要 Selector 事件循环
        link = asyncio.run(_run(make_action()), loop_factory=asyncio.SelectorEventLoop)
    except (StoreError, ValidationError) as exc:
        problem = exc.title if isinstance(exc, StoreError) else settings_problem(exc)
        print(f"操作失败：{problem}", file=sys.stderr)
        return 1
    _print_link(link)
    return 0


def _create_staff(args: argparse.Namespace) -> int:
    def make_action() -> Action:
        staff = StaffInput(email=args.email, name=args.name, role=args.role)
        return lambda session, settings: create_staff(
            session, settings, email=staff.email, display_name=staff.name, role=staff.role
        )

    return _execute(make_action)


def _reset_link(args: argparse.Namespace) -> int:
    def make_action() -> Action:
        email = ResetInput(email=args.email).email
        return lambda session, settings: reset_link(
            session, settings, email=email, resets_totp=args.reset_totp
        )

    return _execute(make_action)


def register(commands: Any) -> None:
    parser = commands.add_parser("accounts", help="建仓库人员的账号，生成重置密码的链接")
    actions = parser.add_subparsers(dest="action", required=True)

    create = actions.add_parser("create-staff", help="建仓库人员的账号，打印设置密码的链接")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True, help="显示名")
    create.add_argument("--role", required=True, choices=[role.value for role in StaffRole])
    create.set_defaults(handler=_create_staff)

    reset = actions.add_parser("reset-link", help="给任意账号生成重置密码的链接，旧的作废")
    reset.add_argument("--email", required=True)
    reset.add_argument(
        "--reset-totp",
        action="store_true",
        help="连两步验证一起重置，验证器丢了时用：设好新密码以后旧的作废",
    )
    reset.set_defaults(handler=_reset_link)
