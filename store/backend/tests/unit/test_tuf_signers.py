"""在线签名器：按 URI 打开，和 root 里的公钥核对（docs/design/store-v1.md 5.6）。KMS 是假的。"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PrivateFormat,
    load_pem_private_key,
)
from securesystemslib.exceptions import UnsupportedLibraryError
from securesystemslib.signer import (
    SIGNER_FOR_URI_SCHEME,
    CryptoSigner,
    Key,
    SecretsHandler,
    Signature,
    Signer,
)

from app.enums import TufRole
from app.tuf.errors import SignerError
from app.tuf.signers import OPTIONAL_EXTRAS, UriSignerProvider, uri_scheme

pytestmark = pytest.mark.unit

ROLE = TufRole.TARGETS


def _write(path: Path, signer: CryptoSigner) -> str:
    path.write_bytes(signer.private_bytes)
    return f"file2:{path.as_posix()}"


def _provider(uri: str, hsm_pin: str = "") -> UriSignerProvider:
    return UriSignerProvider({ROLE.value: uri}, hsm_pin=hsm_pin)


def test_file_signer(tmp_path: Path) -> None:
    """打开过的留着用：第二次不再读文件。"""
    key = CryptoSigner.generate_ecdsa()
    provider = _provider(_write(tmp_path / "targets.pem", key))
    signer = provider.signer(ROLE, key.public_key)
    key.public_key.verify_signature(signer.sign(b"payload"), b"payload")
    (tmp_path / "targets.pem").unlink()
    assert provider.signer(ROLE, key.public_key) is signer


@pytest.mark.security
def test_key_must_match_root(tmp_path: Path) -> None:
    key = CryptoSigner.generate_ecdsa()
    provider = _provider(_write(tmp_path / "targets.pem", key))
    with pytest.raises(SignerError, match="STORE_TUF_TARGETS_SIGNER：.*对不上"):
        provider.signer(ROLE, CryptoSigner.generate_ecdsa().public_key)
    provider.signer(ROLE, key.public_key)


def test_unusable_uris(tmp_path: Path) -> None:
    key = CryptoSigner.generate_ecdsa()
    encrypted = tmp_path / "encrypted.pem"
    encrypted.write_bytes(
        load_pem_private_key(key.private_bytes, None).private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(b"test-secret-value-01")
        )
    )
    garbage = tmp_path / "garbage.pem"
    garbage.write_text("不是密钥", encoding="utf-8")
    cases = {
        f"file2:{encrypted.as_posix()}": "只能读不加密的 PEM",
        f"file2:{garbage.as_posix()}": "打不开签名器",
        f"file2:{(tmp_path / 'missing.pem').as_posix()}": "打不开签名器",
        "envvar:TARGETS_KEY": "不支持这种签名器 URI",
        str(tmp_path / "targets.pem"): "不支持这种签名器 URI",
    }
    for uri, reason in cases.items():
        with pytest.raises(SignerError, match=reason) as caught:
            _provider(uri).signer(ROLE, key.public_key)
        assert str(caught.value).startswith("STORE_TUF_TARGETS_SIGNER：")


def test_missing_setting() -> None:
    with pytest.raises(SignerError, match="没有配置 STORE_TUF_SNAPSHOT_SIGNER"):
        _provider("file2:x").signer(TufRole.SNAPSHOT, CryptoSigner.generate_ecdsa().public_key)


class FakeKmsSigner(Signer):
    """装成 KMS 的签名器：和真的一样，不核对公钥。"""

    key = CryptoSigner.generate_ecdsa()
    pins: list[str] = []

    @property
    def public_key(self) -> Key:
        return self.key.public_key

    @classmethod
    def from_priv_key_uri(
        cls, priv_key_uri: str, public_key: Key, secrets_handler: SecretsHandler | None = None
    ) -> FakeKmsSigner:
        if priv_key_uri.startswith("hsm:") and secrets_handler is not None:
            cls.pins.append(secrets_handler("pin"))
        return cls()

    def sign(self, payload: bytes) -> Signature:
        return self.key.sign(payload)


@pytest.mark.security
def test_kms_key_is_checked_with_a_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """URI 指到了别的密钥，KMS 自己不会报错：靠试签一段发现，坏的签名不会进元数据。"""
    monkeypatch.setitem(SIGNER_FOR_URI_SCHEME, "awskms", FakeKmsSigner)
    provider = _provider("awskms:alias/other")
    with pytest.raises(SignerError, match="对不上"):
        provider.signer(ROLE, CryptoSigner.generate_ecdsa().public_key)
    assert isinstance(provider.signer(ROLE, FakeKmsSigner.key.public_key), FakeKmsSigner)


def test_hsm_gets_the_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(SIGNER_FOR_URI_SCHEME, "hsm", FakeKmsSigner)
    monkeypatch.setattr(FakeKmsSigner, "pins", [])
    public_key = FakeKmsSigner.key.public_key
    with pytest.raises(SignerError, match="STORE_TUF_TARGETS_SIGNER：.*要配 STORE_TUF_HSM_PIN"):
        _provider("hsm:2").signer(ROLE, public_key)
    _provider("hsm:2", hsm_pin="test-secret-value-02").signer(ROLE, public_key)
    assert FakeKmsSigner.pins == ["test-secret-value-02"]


def test_missing_client_library_names_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    def unsupported(*_args: object) -> Signer:
        raise UnsupportedLibraryError("缺库")

    monkeypatch.setattr(Signer, "from_priv_key_uri", unsupported)
    for scheme, extra in OPTIONAL_EXTRAS.items():
        with pytest.raises(SignerError, match=f"先运行 uv sync --extra {extra}$"):
            _provider(f"{scheme}:key").signer(ROLE, FakeKmsSigner.key.public_key)


def test_extras_exist_in_pyproject() -> None:
    path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    project = tomllib.loads(path.read_text(encoding="utf-8"))["project"]
    extras = project["optional-dependencies"]
    assert set(OPTIONAL_EXTRAS.values()) <= extras.keys()
    for extra in OPTIONAL_EXTRAS.values():
        assert extras[extra][0].startswith(f"securesystemslib[{extra}]")


def test_paths_are_not_mistaken_for_uris() -> None:
    assert uri_scheme(r"C:\keys\targets.pem") is None
    assert uri_scheme("/keys/targets.pem") is None
    assert uri_scheme("file2:/keys/targets.pem") == "file2"
    assert set(OPTIONAL_EXTRAS) <= SIGNER_FOR_URI_SCHEME.keys(), "securesystemslib 都认得"
