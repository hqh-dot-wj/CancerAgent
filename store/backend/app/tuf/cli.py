"""root 仪式和换在线密钥的命令（docs/design/store-v1.md 5.5）。

- tuf root init：生成第一版 root 的草稿；带 --from 时是下一版，只写要换的密钥，都不写就是续期；
- tuf root sign：给草稿加一个离线签名；
- tuf root show：看一份 root；
- tuf root publish：签够以后发布，在 store-worker 的环境里跑；
- tuf online rotate：换一把在线密钥，生成下一版 root 的草稿；
- tuf dev-keys：生成开发用的密钥。

离线密钥的口令从 STORE_TUF_KEY_PASSPHRASE 读，没有就在终端上问。私钥和口令不打印、不写日志。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.config import get_settings, settings_problem
from app.enums import TufRole
from app.tuf import commands
from app.tuf.ceremony import ONLINE_ROLES
from app.tuf.errors import TufError

KEY_HELP = "PEM 公钥文件，或者签名器 URI"

type Command = Callable[[argparse.Namespace], None]


def _guarded(command: Command) -> Callable[[argparse.Namespace], int]:
    def handle(args: argparse.Namespace) -> int:
        try:
            command(args)
        except TufError as exc:
            print(f"操作失败：{exc}", file=sys.stderr)
            return 1
        except ValidationError as exc:
            print(f"设置不对：{settings_problem(exc)}", file=sys.stderr)
            return 1
        return 0

    return handle


def _run[T](work: Coroutine[Any, Any, T]) -> T:
    # psycopg 的 async 在 Windows 上要 Selector 事件循环
    return asyncio.run(work, loop_factory=asyncio.SelectorEventLoop)


def _init(args: argparse.Namespace) -> None:
    online = {role: getattr(args, role.value) for role in ONLINE_ROLES}
    commands.save_draft(args.out, commands.init_draft(args.root_key, online, args.current))


def _sign(args: argparse.Namespace) -> None:
    commands.sign_draft(args.file, args.key, args.current)


def _show(args: argparse.Namespace) -> None:
    print("\n".join(commands.describe_root(commands.read_root(args.file))))


def _publish(args: argparse.Namespace) -> None:
    result = _run(commands.publish_draft(get_settings(), args.file))
    if not result.is_new:
        print(f"第 {result.version} 版 root 早就发布过了")
        return
    print(f"第 {result.version} 版 root 已发布")
    if result.resigned:
        print(f"重签了 {'、'.join(role.value for role in result.resigned)}")


def _rotate(args: argparse.Namespace) -> None:
    if args.current is not None:
        current = commands.read_root(args.current).signed
    else:
        current = _run(commands.load_current_root(get_settings()))
    draft = commands.rotate_draft(TufRole(args.role), args.signer, current)
    commands.save_draft(args.out, draft)


def _dev_keys(args: argparse.Namespace) -> None:
    commands.create_dev_keys(args.out)


def _add_root_commands(groups: Any) -> None:
    root = groups.add_parser("root", help="root 仪式").add_subparsers(dest="action", required=True)

    init = root.add_parser("init", help="生成 root 草稿")
    init.add_argument(
        "--root-key", action="append", default=[], metavar="KEY", help=f"离线密钥，三把：{KEY_HELP}"
    )
    for role in ONLINE_ROLES:
        init.add_argument(f"--{role.value}", metavar="KEY", help=f"在线密钥：{KEY_HELP}")
    init.add_argument("--from", dest="current", type=Path, help="现有的 root，出下一版时给")
    init.add_argument("--out", type=Path, required=True, help="草稿写到哪")
    init.set_defaults(handler=_guarded(_init))

    sign = root.add_parser("sign", help="给草稿加一个离线签名")
    sign.add_argument("file", type=Path, help="草稿")
    sign.add_argument("--key", required=True, help="加密的 PEM 私钥文件，或者 hsm: 的 URI")
    sign.add_argument("--from", dest="current", type=Path, help="上一版 root，换离线密钥时给")
    sign.set_defaults(handler=_guarded(_sign))

    show = root.add_parser("show", help="看一份 root")
    show.add_argument("file", type=Path)
    show.set_defaults(handler=_guarded(_show))

    publish = root.add_parser("publish", help="发布签好的 root")
    publish.add_argument("file", type=Path)
    publish.set_defaults(handler=_guarded(_publish))


def _add_online_commands(groups: Any) -> None:
    online = groups.add_parser("online", help="在线密钥")
    rotate = online.add_subparsers(dest="action", required=True).add_parser(
        "rotate", help="换一把在线密钥，生成下一版 root 的草稿"
    )
    rotate.add_argument("--role", required=True, choices=[role.value for role in ONLINE_ROLES])
    rotate.add_argument("--signer", required=True, help=f"新的密钥：{KEY_HELP}")
    rotate.add_argument("--from", dest="current", type=Path, help="现有的 root，不给就从数据库读")
    rotate.add_argument("--out", type=Path, required=True, help="草稿写到哪")
    rotate.set_defaults(handler=_guarded(_rotate))


def register(subcommands: Any) -> None:
    parser = subcommands.add_parser("tuf", help="签名索引：root 仪式、换在线密钥")
    groups = parser.add_subparsers(dest="group", required=True)
    _add_root_commands(groups)
    _add_online_commands(groups)
    dev_keys = groups.add_parser("dev-keys", help="生成开发用的密钥")
    dev_keys.add_argument("--out", type=Path, required=True, help="放密钥的目录")
    dev_keys.set_defaults(handler=_guarded(_dev_keys))
