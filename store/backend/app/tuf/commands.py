"""store-cli tuf 各个命令的实现，参数见 cli.py（docs/design/store-v1.md 5.5）。

只有 publish_draft、load_current_root 连数据库，其余在断网的机器上就能跑，所以设置用
CeremonySettings，不用 StoreSettings（它要填数据库地址）。
"""

from __future__ import annotations

import getpass
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from securesystemslib.signer import Key
from tuf.api.exceptions import RepositoryError
from tuf.api.metadata import Metadata, Root

from app.config import StoreSettings
from app.database import StoreDatabaseManager
from app.enums import TufRole
from app.ids import utcnow
from app.storage import S3PackageStorage
from app.tuf.ceremony import (
    missing_signatures,
    new_root,
    next_root,
    online_key,
    review_roles,
    sign_root,
)
from app.tuf.errors import KeyFileError, RootRejectedError
from app.tuf.keys import DEV_ONLINE_NAMES, open_offline_signer, read_public_key, write_dev_keys
from app.tuf.root_publishing import RootResult, publish_root
from app.tuf.signers import UriSignerProvider
from app.tuf.state import SigningContext, load_state


def _ask_passphrase() -> str:
    try:
        return getpass.getpass("离线密钥的口令：")
    except EOFError:  # 没有终端可以输入，如在脚本里跑
        return ""


class CeremonySettings(BaseSettings):
    """root 仪式要用的几项，取值范围和 StoreSettings 里的一样。"""

    model_config = SettingsConfigDict(
        env_prefix="STORE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["dev", "staging", "prod"] = "dev"
    tuf_root_ttl_days: int = Field(default=365, ge=1, le=730)
    tuf_key_passphrase: SecretStr = SecretStr("")

    def read_secret(self, _name: str) -> str:
        """离线密钥的口令、HSM 的 PIN：设置里没有就在终端上问，不回显。"""
        secret = self.tuf_key_passphrase.get_secret_value() or _ask_passphrase()
        if not secret:
            raise KeyFileError("没有给口令")
        return secret


def read_root(path: Path) -> Metadata[Root]:
    try:
        metadata = Metadata[Root].from_bytes(path.read_bytes())
    except OSError as exc:
        raise RootRejectedError(f"读不了 {path}：{exc.strerror}") from exc
    except RepositoryError as exc:
        raise RootRejectedError(f"{path} 不是 TUF 元数据") from exc
    if not isinstance(metadata.signed, Root):
        raise RootRejectedError(f"{path} 不是 root 元数据")
    return metadata


def _create_file(path: Path, draft: Metadata[Root]) -> None:
    """已有的文件可能带着签名，不覆盖。"""
    try:
        with path.open("xb") as file:
            file.write(draft.to_bytes())
    except FileExistsError as exc:
        raise RootRejectedError(f"{path} 已经存在，不覆盖") from exc


def _replace_file(path: Path, draft: Metadata[Root]) -> None:
    """先写临时文件再换上去：写到一半断电，原来的签名还在。"""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_bytes(draft.to_bytes())
    os.replace(temporary, path)


def _key_sources(
    settings: CeremonySettings, sources: Mapping[TufRole, str | None]
) -> dict[TufRole, Key]:
    return {
        role: read_public_key(source, settings.read_secret)
        for role, source in sources.items()
        if source is not None
    }


def init_draft(
    root_sources: list[str], online_sources: Mapping[TufRole, str | None], current: Path | None
) -> Metadata[Root]:
    settings = CeremonySettings()
    expires = utcnow() + timedelta(days=settings.tuf_root_ttl_days)
    root_keys = [read_public_key(source, settings.read_secret) for source in root_sources]
    online = _key_sources(settings, online_sources)
    if current is None:
        return new_root(root_keys, online, expires=expires)
    return next_root(read_root(current).signed, root_keys, online, expires=expires)


def rotate_draft(role: TufRole, source: str, current: Root) -> Metadata[Root]:
    settings = CeremonySettings()
    key = read_public_key(source, settings.read_secret)
    if key.keyid == online_key(current, role).keyid:
        raise RootRejectedError(f"{role.value} 现在用的就是这把密钥")
    expires = utcnow() + timedelta(days=settings.tuf_root_ttl_days)
    return next_root(current, [], {role: key}, expires=expires)


def save_draft(path: Path, draft: Metadata[Root]) -> None:
    _create_file(path, draft)
    print(f"第 {draft.signed.version} 版 root 的草稿写到了 {path}")
    print(f"还差 {missing_signatures(draft, draft.signed)} 个签名")


def sign_draft(path: Path, key: str, previous: Path | None) -> None:
    draft = read_root(path)
    current = read_root(previous).signed if previous is not None else None
    signer = open_offline_signer(key, CeremonySettings().read_secret)
    sign_root(draft, signer, current)
    _replace_file(path, draft)
    print(f"签好了，密钥 {signer.public_key.keyid}")
    print(_missing_line("这一版 root", draft, draft.signed))
    if current is not None:
        print(_missing_line("上一版 root", draft, current))
    elif draft.signed.version > 1:
        print("上一版 root 要求的签名没有核对，加 --from 一起看")


def _missing_line(label: str, draft: Metadata[Root], judge: Root) -> str:
    missing = missing_signatures(draft, judge)
    return f"{label} 要求的签名{f'还差 {missing} 个' if missing else '够了'}"


def _root_problems(root: Root) -> list[str]:
    """这份 root 不能用的原因。keyid 和公钥对不上时，列出来的 keyid 不能信，要先说。"""
    try:
        review_roles(root)
    except RootRejectedError as exc:
        return [f"不合规：{exc}"]
    return []


def describe_root(metadata: Metadata[Root]) -> list[str]:
    root = metadata.signed
    result = root.get_verification_result(
        TufRole.ROOT.value, metadata.signed_bytes, metadata.signatures
    )
    lines = [f"版本 {root.version}，{root.expires:%Y-%m-%d %H:%M} UTC 过期"]
    lines += _root_problems(root)
    lines.append(f"有效签名 {len(result.signed)} 个，{'够了' if result else '还不够'}")
    for role in TufRole:
        delegated = root.get_delegated_role(role.value)
        lines.append(f"{role.value}：门限 {delegated.threshold}")
        lines += [
            f"  {key_id}{'  已签名' if role is TufRole.ROOT and key_id in result.signed else ''}"
            for key_id in delegated.keyids
        ]
    return lines


@asynccontextmanager
async def _signing_context(settings: StoreSettings) -> AsyncIterator[SigningContext]:
    database = StoreDatabaseManager(settings)
    try:
        yield SigningContext(
            settings=settings,
            session_factory=database.session_factory,
            storage=S3PackageStorage(settings),
            signers=UriSignerProvider(
                settings.signer_uris(), hsm_pin=settings.tuf_hsm_pin.get_secret_value()
            ),
        )
    finally:
        await database.dispose()


async def load_current_root(settings: StoreSettings) -> Root:
    """现在上线的 root。"""
    async with _signing_context(settings) as ctx, ctx.session_factory() as session:
        return (await load_state(session)).root.signed


async def publish_draft(settings: StoreSettings, path: Path) -> RootResult:
    draft = read_root(path)
    async with _signing_context(settings) as ctx:
        return await publish_root(ctx, draft)


def create_dev_keys(directory: Path) -> None:
    settings = CeremonySettings()
    if settings.app_env != "dev":
        raise KeyFileError("dev-keys 生成的密钥只能用于开发环境")
    write_dev_keys(directory, settings.read_secret("passphrase"))
    print(f"密钥写到了 {directory}，在 .env 里配上在线签名器：")
    for name in DEV_ONLINE_NAMES:
        location = (directory / f"{name}.pem").resolve().as_posix()
        print(f"STORE_TUF_{name.upper()}_SIGNER=file2:{location}")
