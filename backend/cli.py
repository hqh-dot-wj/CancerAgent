"""企业智能体平台后端运维与开发 CLI。

常用命令（在仓库根目录执行）：
- uv run --directory backend python cli.py gen-key --count 2
- uv run --directory backend python cli.py check-env
- uv run --directory backend python cli.py check-deps
- uv run --directory backend python cli.py export-openapi --check
- uv run --directory backend python cli.py create-superadmin --username admin
- uv run --directory backend python cli.py reset-password --username admin
- uv run --directory backend python cli.py kb-eval-matrix --kb <知识库 id>
  （按固定组合各跑一次评测，会调用模型、产生费用：先列出组合等确认，--yes 跳过确认）
- uv run --directory backend python cli.py store reset-trust
  （平台换了仓库时清掉信任的签名元数据，下次同步从 root 文件重新开始：先等确认，--yes 跳过确认）
"""

from __future__ import annotations

import argparse
import asyncio
import secrets
import sys
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.audit import SqlAuditSink
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.iam.bootstrap import BootstrapError, create_super_admin, reset_password
from app.iam.ports import SessionStore, UserRecord
from app.iam.repo import SqlAlchemyIamStore
from app.iam.sessions import RedisSessionStore
from app.toolhub.store_client.reset import run_reset_trust
from scripts.export_openapi import main as export_openapi_main
from scripts.kb_eval_matrix import EVAL_MATRIX_COMMAND, add_eval_matrix_command, run_eval_matrix

CREATE_SUPERADMIN = "create-superadmin"
RESET_COMMAND = "reset-password"
ACCOUNT_COMMANDS = frozenset({CREATE_SUPERADMIN, RESET_COMMAND})
STORE_COMMAND = "store"
RESET_TRUST = "reset-trust"


def _cmd_gen_key(count: int) -> int:
    for idx in range(count):
        print(f"key_{idx + 1}={secrets.token_urlsafe(36)}")
    return 0


def _cmd_check_env() -> int:
    try:
        settings = Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        print("环境配置校验失败：", file=sys.stderr)
        print(exc, file=sys.stderr)
        return 1

    ring_versions = sorted(settings.master_key_ring().keys())
    print(
        f"环境配置校验通过: env={settings.app_env}, "
        f"active_key_version={settings.encryption_master_key_version}, "
        f"key_ring_versions={ring_versions}, "
        f"s3_bucket={settings.s3_bucket}"
    )
    return 0


async def _run_check_deps() -> int:
    try:
        settings = Settings()  # type: ignore[call-arg]
    except ValidationError as exc:
        print(f"环境配置不完整，无法检测依赖: {exc}", file=sys.stderr)
        return 1

    db = DatabaseManager(settings)
    redis = RedisManager(settings)
    storage = S3StorageClient(settings)
    checks: dict[str, Callable[[], Awaitable[Mapping[str, Any]]]] = {
        "postgres+pgvector": db.check_health,
        "redis": redis.check_health,
        "s3_storage": storage.check_health,
    }
    exit_code = 0
    try:
        for name, fn in checks.items():
            try:
                result = await fn()
                print(f"[OK]   {name}: {result}")
            except Exception as exc:
                exit_code = 1
                print(f"[FAIL] {name}: {exc}", file=sys.stderr)
    finally:
        await redis.aclose()
        await db.dispose()
    return exit_code


async def execute_account_command(
    command: str,
    *,
    username: str,
    display_name: str | None,
    session_factory: async_sessionmaker[AsyncSession],
    sessions: SessionStore,
    min_length: int,
) -> tuple[UserRecord, str]:
    """在一个事务里执行账号命令，全部成功才提交；返回（用户, 初始密码）。"""
    async with session_factory() as session:
        store = SqlAlchemyIamStore(session)
        audit = SqlAuditSink(session)
        if command == CREATE_SUPERADMIN:
            result = await create_super_admin(
                store, audit, username=username, display_name=display_name, min_length=min_length
            )
        else:
            result = await reset_password(
                store, sessions, audit, username=username, min_length=min_length
            )
        await session.commit()
    return result


async def _run_account_command(args: argparse.Namespace) -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        print(f"环境配置不完整：{exc}", file=sys.stderr)
        return 1
    db = DatabaseManager(settings)
    redis = RedisManager(settings)
    try:
        user, initial = await execute_account_command(
            args.command,
            username=args.username,
            display_name=getattr(args, "display_name", None),
            session_factory=db.session_factory,
            sessions=RedisSessionStore.from_settings(redis.client, settings),
            min_length=settings.password_min_length,
        )
    except BootstrapError as exc:
        print(f"操作失败：{exc}", file=sys.stderr)
        return 1
    finally:
        await redis.aclose()
        await db.dispose()
    if not user.is_active:
        print("注意：该账号已停用，启用后才能登录", file=sys.stderr)
    # 初始密码只在这里出现一次：只写标准输出，不进日志
    print(f"用户名：{user.username}")
    print(f"初始密码（只显示这一次，首次登录后须修改）：{initial}")
    return 0


def _add_account_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_admin = sub.add_parser(CREATE_SUPERADMIN, help="创建超级管理员，初始密码只显示一次")
    p_admin.add_argument("--username", required=True, help="登录用户名")
    p_admin.add_argument("--display-name", default=None, help="显示名，默认与用户名相同")
    p_reset = sub.add_parser(RESET_COMMAND, help="重置密码：解锁、强制下线，新初始密码只显示一次")
    p_reset.add_argument("--username", required=True, help="登录用户名")


def _add_store_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    p_store = sub.add_parser(STORE_COMMAND, help="工具与技能仓库的运维命令")
    commands = p_store.add_subparsers(dest="store_command", required=True)
    p_trust = commands.add_parser(RESET_TRUST, help="清掉信任的签名元数据，平台换了仓库时用")
    p_trust.add_argument("--yes", action="store_true", help="不再询问，直接执行")


def _run_database_command(args: argparse.Namespace) -> int:
    """要连库的命令：账号命令、知识库评测矩阵、仓库的运维命令。"""
    if args.command in ACCOUNT_COMMANDS:
        # psycopg 异步模式不支持 Windows 默认的 Proactor 事件循环；其他平台本来就是 Selector
        return asyncio.run(_run_account_command(args), loop_factory=asyncio.SelectorEventLoop)
    if args.command == EVAL_MATRIX_COMMAND:
        return run_eval_matrix(args.kb, assume_yes=args.yes)
    if args.command == STORE_COMMAND and args.store_command == RESET_TRUST:
        return run_reset_trust(assume_yes=args.yes)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-platform-cli", description="平台运维与开发工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_key = sub.add_parser("gen-key", help="生成符合安全长度要求的随机主密钥/会话密钥")
    p_key.add_argument("--count", type=int, default=1, help="生成密钥数量")

    sub.add_parser("check-env", help="校验当前环境变量配置与生产安全守卫")
    sub.add_parser("check-deps", help="检测 PostgreSQL+pgvector / Redis / S3 对象存储连通性")

    p_oa = sub.add_parser("export-openapi", help="导出或比对 docs/api/openapi.json")
    p_oa.add_argument("--check", action="store_true", help="仅检测契约是否漂移")
    _add_account_commands(sub)
    add_eval_matrix_command(sub)
    _add_store_commands(sub)

    args = parser.parse_args(argv)
    if args.command == "gen-key":
        return _cmd_gen_key(max(1, args.count))
    if args.command == "check-env":
        return _cmd_check_env()
    if args.command == "check-deps":
        return asyncio.run(_run_check_deps())
    if args.command == "export-openapi":
        return export_openapi_main(["--check"] if args.check else [])
    return _run_database_command(args)


if __name__ == "__main__":
    raise SystemExit(main())
