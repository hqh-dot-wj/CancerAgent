"""root 仪式用的密钥（docs/design/store-v1.md 5.1、5.5）。统一用 ECDSA P-256。

- 公钥从 PEM 文件读，或者按签名器 URI 向 KMS、HSM 要；
- 离线私钥是加密的 PEM 文件，或者在 HSM 里。私钥和口令只留在内存里，不打印、不写日志。
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PrivateFormat,
    load_pem_private_key,
    load_pem_public_key,
)
from securesystemslib.exceptions import UnsupportedLibraryError
from securesystemslib.signer import (
    ECDSA_SHA2_NISTP256,
    AWSSigner,
    AzureSigner,
    CryptoSigner,
    GCPSigner,
    HSMSigner,
    SecretsHandler,
    Signer,
    SSlibKey,
)

from app.enums import TufRole
from app.tuf.errors import KeyFileError
from app.tuf.signers import (
    FILE_SCHEME,
    HSM_SCHEME,
    VAULT_SCHEME,
    missing_library,
    open_signer,
    uri_scheme,
)

PRIVATE_FILE_MODE = 0o600
DEV_ROOT_NAMES = ("root-1", "root-2", "root-3")
DEV_ONLINE_NAMES = (TufRole.TARGETS.value, TufRole.SNAPSHOT.value, TufRole.TIMESTAMP.value)


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise KeyFileError(f"读不了 {path}：{exc.strerror}") from exc


def _public_pem(path: Path) -> SSlibKey:
    try:
        return SSlibKey.from_crypto(load_pem_public_key(_read(path)))
    except ValueError as exc:
        raise KeyFileError(f"{path} 不是 PEM 公钥") from exc


def _plain_private_pem(path: Path) -> PrivateKeyTypes:
    try:
        return load_pem_private_key(_read(path), None)
    except TypeError as exc:
        raise KeyFileError(f"{path} 加了密，在线签名器只能读不加密的 PEM") from exc
    except ValueError as exc:
        raise KeyFileError(f"{path} 不是 PEM 私钥") from exc


def _hsm_public_key(uri: str, secrets: SecretsHandler) -> SSlibKey:
    parts = urlparse(uri)
    label = dict(parse_qsl(parts.query)).get("label")
    return HSMSigner.import_(int(parts.path) if parts.path else None, label, secrets)[1]


def _azure_public_key(uri: str) -> SSlibKey:
    """azurekms://<保管库>.vault.azure.net/keys/<名称>/<版本>；只取得到最新版本的公钥。"""
    parts = urlparse(uri)
    name = parts.path.removeprefix("/keys/").partition("/")[0]
    latest, key = AzureSigner.import_(parts.netloc.partition(".")[0], name)
    if latest != uri:
        raise KeyFileError("URI 写的不是 Key Vault 里最新的版本，换成最新的，或者给公钥的 PEM 文件")
    return key


def _imported_public_key(scheme: str, uri: str, secrets: SecretsHandler) -> SSlibKey:
    location = uri.partition(":")[2]
    if scheme == HSM_SCHEME:
        return _hsm_public_key(uri, secrets)
    if scheme == "awskms":
        return AWSSigner.import_(location, ECDSA_SHA2_NISTP256)[1]
    if scheme == "gcpkms":
        return GCPSigner.import_(location)[1]
    return _azure_public_key(uri)


def _uri_public_key(scheme: str, uri: str, secrets: SecretsHandler) -> SSlibKey:
    if scheme == FILE_SCHEME:
        private = _plain_private_pem(Path(uri.partition(":")[2]))
        return SSlibKey.from_crypto(private.public_key())
    if scheme == VAULT_SCHEME:
        raise KeyFileError("Vault 的公钥要先导出成 PEM 文件，这里写文件路径")
    try:
        key = _imported_public_key(scheme, uri, secrets)
    except UnsupportedLibraryError as exc:
        raise missing_library(scheme) from exc
    # 各家给的 PEM 换行不一样，keyid 按内容算：统一转一遍，同一把密钥只有一个 keyid
    return SSlibKey.from_crypto(load_pem_public_key(key.keyval["public"].encode()))


def read_public_key(source: str, secrets: SecretsHandler) -> SSlibKey:
    """source 是 PEM 公钥文件，或者签名器的 URI。"""
    scheme = uri_scheme(source)
    key = _public_pem(Path(source)) if scheme is None else _uri_public_key(scheme, source, secrets)
    if key.scheme != ECDSA_SHA2_NISTP256:
        raise KeyFileError(f"{source} 不是 ECDSA P-256 的密钥")
    return key


def _encrypted_private_pem(path: Path, secrets: SecretsHandler) -> PrivateKeyTypes:
    data = _read(path)
    try:
        load_pem_private_key(data, None)
    except TypeError:  # 加了密，正是要的
        pass
    except ValueError as exc:
        raise KeyFileError(f"{path} 不是 PEM 私钥") from exc
    else:
        raise KeyFileError(f"{path} 没有加密，离线密钥要加密保存")
    try:
        return load_pem_private_key(data, secrets("passphrase").encode())
    except ValueError as exc:
        raise KeyFileError(f"{path} 的口令不对") from exc


def open_offline_signer(source: str, secrets: SecretsHandler) -> Signer:
    """离线密钥：hsm: 的 URI，或者加密的 PEM 私钥文件。"""
    scheme = uri_scheme(source)
    if scheme == HSM_SCHEME:
        return open_signer(source, read_public_key(source, secrets), secrets)
    if scheme is not None:
        raise KeyFileError("离线密钥只能是加密的 PEM 文件，或者 hsm: 的 URI")
    signer = CryptoSigner(_encrypted_private_pem(Path(source), secrets))
    if signer.public_key.scheme != ECDSA_SHA2_NISTP256:
        raise KeyFileError(f"{source} 不是 ECDSA P-256 的密钥")
    return signer


def _create(path: Path, data: bytes) -> None:
    """只有自己能读写；同名文件已经存在时报错。"""

    def opener(name: str, flags: int) -> int:
        return os.open(name, flags, PRIVATE_FILE_MODE)

    with open(path, "xb", opener=opener) as file:
        file.write(data)


def _write_key_pair(directory: Path, name: str, passphrase: str | None) -> None:
    signer = CryptoSigner.generate_ecdsa()
    private = signer.private_bytes
    if passphrase is not None:
        private = load_pem_private_key(private, None).private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(passphrase.encode())
        )
    _create(directory / f"{name}.pem", private)
    _create(directory / f"{name}.pub.pem", signer.public_key.keyval["public"].encode())


def write_dev_keys(directory: Path, passphrase: str) -> Sequence[str]:
    """开发用的六对密钥：三把离线的用口令加密，三把在线的不加密。返回名字，已有的文件不覆盖。"""
    names = (*DEV_ROOT_NAMES, *DEV_ONLINE_NAMES)
    directory.mkdir(parents=True, exist_ok=True)
    files = [f"{name}{suffix}" for name in names for suffix in (".pem", ".pub.pem")]
    taken = [file for file in files if (directory / file).exists()]
    if taken:
        raise KeyFileError(f"{directory} 里已经有 {'、'.join(taken)}，不覆盖")
    for name in names:
        _write_key_pair(directory, name, passphrase if name in DEV_ROOT_NAMES else None)
    return names
