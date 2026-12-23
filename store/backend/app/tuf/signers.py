"""在线签名器（docs/design/store-v1.md 5.6）。

URI 交给 securesystemslib，代码里不写死哪一家。它的 KMS、Vault、HSM 签名器不核对公钥，指错了密钥
也照签；所以打开以后先签一段固定的探测内容，用 root 里的公钥验过才交出去。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from securesystemslib.exceptions import (
    KeyMismatchError,
    UnsupportedLibraryError,
    UnverifiedSignatureError,
)
from securesystemslib.signer import Key, SecretsHandler, Signer

from app.enums import TufRole
from app.tuf.errors import SignerError

FILE_SCHEME = "file2"
HSM_SCHEME = "hsm"
VAULT_SCHEME = "hv"
# 签名器 URI 的类型 → 缺客户端库时要装的可选依赖（pyproject.toml）
OPTIONAL_EXTRAS = {
    "awskms": "awskms",
    "azurekms": "azurekms",
    "gcpkms": "gcpkms",
    HSM_SCHEME: "hsm",
    VAULT_SCHEME: "vault",
}
PROBE = b"agent-platform-store/signer-probe/v1"


class SignerProvider(Protocol):
    def signer(self, role: TufRole, public_key: Key) -> Signer:
        """角色的签名器。public_key 取自 root 元数据；和配置的私钥对不上时抛异常。"""
        ...


def uri_scheme(source: str) -> str | None:
    """签名器 URI 的类型，不是签名器 URI 时为空。按名单认：Windows 的路径里也有冒号。"""
    scheme = source.partition(":")[0]
    return scheme if scheme == FILE_SCHEME or scheme in OPTIONAL_EXTRAS else None


def missing_library(scheme: str) -> SignerError:
    extra = OPTIONAL_EXTRAS.get(scheme, scheme)
    return SignerError(f"{scheme}: 缺客户端库，先运行 uv sync --extra {extra}")


def open_signer(uri: str, public_key: Key, secrets: SecretsHandler) -> Signer:
    """打开签名器，确认它的私钥和 public_key 是一对。连不上 KMS 这类错误原样抛出。"""
    scheme = uri_scheme(uri)
    if scheme is None:
        raise SignerError("不支持这种签名器 URI")
    try:
        signer = Signer.from_priv_key_uri(uri, public_key, secrets)
        public_key.verify_signature(signer.sign(PROBE), PROBE)
    except UnsupportedLibraryError as exc:
        raise missing_library(scheme) from exc
    except (KeyMismatchError, UnverifiedSignatureError) as exc:
        raise SignerError("签名器的私钥和 root 里的公钥对不上") from exc
    except TypeError as exc:  # cryptography：PEM 加了密，又没有口令
        raise SignerError("file2: 只能读不加密的 PEM，加密的私钥只在 root 仪式上用") from exc
    except (OSError, ValueError) as exc:
        raise SignerError(f"打不开签名器：{exc}") from exc
    return signer


class UriSignerProvider:
    """按 STORE_TUF_{角色}_SIGNER 打开签名器；同一把密钥核对过一次就留着用。"""

    def __init__(self, uris: Mapping[str, str], *, hsm_pin: str = "") -> None:
        self._uris = dict(uris)
        self._hsm_pin = hsm_pin
        self._opened: dict[tuple[TufRole, str], Signer] = {}

    def signer(self, role: TufRole, public_key: Key) -> Signer:
        opened = self._opened.get((role, public_key.keyid))
        if opened is None:
            opened = self._open(role, public_key)
            self._opened[role, public_key.keyid] = opened
        return opened

    def _open(self, role: TufRole, public_key: Key) -> Signer:
        setting = f"STORE_TUF_{role.value.upper()}_SIGNER"
        uri = self._uris.get(role.value)
        if uri is None:
            raise SignerError(f"没有配置 {setting}")
        try:
            return open_signer(uri, public_key, self._secret)
        except SignerError as exc:
            raise SignerError(f"{setting}：{exc}") from exc

    def _secret(self, _name: str) -> str:
        if not self._hsm_pin:
            raise SignerError("hsm: 签名器要配 STORE_TUF_HSM_PIN")
        return self._hsm_pin
