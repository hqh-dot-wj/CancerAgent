"""读公钥、打开离线私钥、生成开发用的密钥（docs/design/store-v1.md 5.5）。KMS、HSM 是假的。"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    KeySerializationEncryption,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from securesystemslib.signer import (
    AWSSigner,
    AzureSigner,
    CryptoSigner,
    GCPSigner,
    HSMSigner,
    SSlibKey,
)

from app.tuf.errors import KeyFileError
from app.tuf.keys import open_offline_signer, read_public_key, write_dev_keys

pytestmark = pytest.mark.unit

PASSPHRASE = "test-secret-value-01"


def _secret(_name: str) -> str:
    return PASSPHRASE


def _no_secret(_name: str) -> str:
    raise AssertionError("用不着口令")


def _write_private(path: Path, key: PrivateKeyTypes, passphrase: str | None = None) -> Path:
    encryption: KeySerializationEncryption = NoEncryption()
    if passphrase is not None:
        encryption = BestAvailableEncryption(passphrase.encode())
    path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, encryption))
    return path


def _write_public(path: Path, key: PrivateKeyTypes) -> Path:
    path.write_bytes(key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    return path


def test_public_key_from_a_file_or_a_signer(tmp_path: Path) -> None:
    """同一把密钥，从公钥文件、换行不同的公钥文件、签名器 URI 读出来，keyid 都一样。"""
    key = ec.generate_private_key(ec.SECP256R1())
    public = _write_public(tmp_path / "key.pub.pem", key)
    windows = tmp_path / "crlf.pub.pem"
    windows.write_bytes(public.read_bytes().replace(b"\n", b"\r\n") + b"\r\n")
    private = _write_private(tmp_path / "key.pem", key)
    sources = [str(public), str(windows), f"file2:{private.as_posix()}"]
    key_ids = {read_public_key(source, _no_secret).keyid for source in sources}
    assert key_ids == {SSlibKey.from_crypto(key.public_key()).keyid}


@pytest.mark.parametrize(
    "generate",
    [
        lambda: ec.generate_private_key(ec.SECP384R1()),
        lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048),
        ed25519.Ed25519PrivateKey.generate,
    ],
    ids=["P-384", "RSA", "Ed25519"],
)
def test_other_algorithms_are_refused(
    tmp_path: Path, generate: Callable[[], PrivateKeyTypes]
) -> None:
    key = generate()
    public = _write_public(tmp_path / "key.pub.pem", key)
    with pytest.raises(KeyFileError, match="不是 ECDSA P-256 的密钥"):
        read_public_key(str(public), _no_secret)
    private = _write_private(tmp_path / "key.pem", key, PASSPHRASE)
    with pytest.raises(KeyFileError, match="不是 ECDSA P-256 的密钥"):
        open_offline_signer(str(private), _secret)


def test_unreadable_public_keys(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    private = _write_private(tmp_path / "key.pem", key)
    encrypted = _write_private(tmp_path / "encrypted.pem", key, PASSPHRASE)
    text = tmp_path / "notes.txt"
    text.write_text("不是密钥", encoding="utf-8")
    cases = {
        str(tmp_path / "missing.pem"): "读不了",
        str(private): "不是 PEM 公钥",
        str(text): "不是 PEM 公钥",
        f"file2:{encrypted.as_posix()}": "加了密",
        f"file2:{text.as_posix()}": "不是 PEM 私钥",
        "hv:signing-key": "先导出成 PEM 文件",
    }
    for source, reason in cases.items():
        with pytest.raises(KeyFileError, match=reason):
            read_public_key(source, _no_secret)


@pytest.mark.parametrize(
    ("signer", "uri", "arguments"),
    [
        (AWSSigner, "awskms:alias/store-targets", ("alias/store-targets", "ecdsa-sha2-nistp256")),
        (
            GCPSigner,
            "gcpkms:projects/p/locations/l/keyRings/r/cryptoKeys/k/cryptoKeyVersions/1",
            ("projects/p/locations/l/keyRings/r/cryptoKeys/k/cryptoKeyVersions/1",),
        ),
        (
            AzureSigner,
            "azurekms://store.vault.azure.net/keys/targets/0123",
            ("store", "targets"),
        ),
        (HSMSigner, "hsm:2?label=YubiKey+PIV+%231", (2, "YubiKey PIV #1", _secret)),
        (HSMSigner, "hsm:", (None, None, _secret)),
    ],
    ids=["aws", "gcp", "azure", "hsm", "hsm-default"],
)
def test_public_key_from_a_kms(
    monkeypatch: pytest.MonkeyPatch, signer: Any, uri: str, arguments: tuple[Any, ...]
) -> None:
    """按 URI 向对应的服务要公钥。它们给的 PEM 换行各不相同，keyid 要和从文件读的一样。"""
    key = CryptoSigner.generate_ecdsa().public_key
    pem = key.keyval["public"].replace("\n", "\r\n")
    received: list[tuple[Any, ...]] = []

    def import_key(*args: Any) -> tuple[str, SSlibKey]:
        received.append(args)
        return uri, SSlibKey("other-keyid", key.keytype, key.scheme, {"public": pem})

    monkeypatch.setattr(signer, "import_", import_key)
    assert read_public_key(uri, _secret).keyid == key.keyid
    assert received == [arguments]


def test_azure_uri_must_point_at_the_latest_version(monkeypatch: pytest.MonkeyPatch) -> None:
    key = CryptoSigner.generate_ecdsa().public_key
    latest = "azurekms://store.vault.azure.net/keys/targets/new"
    monkeypatch.setattr(AzureSigner, "import_", lambda *_args: (latest, key))
    with pytest.raises(KeyFileError, match="不是 Key Vault 里最新的版本"):
        read_public_key("azurekms://store.vault.azure.net/keys/targets/old", _no_secret)


@pytest.mark.security
def test_offline_keys_must_be_encrypted(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    encrypted = _write_private(tmp_path / "encrypted.pem", key, PASSPHRASE)
    signer = open_offline_signer(str(encrypted), _secret)
    signer.public_key.verify_signature(signer.sign(b"payload"), b"payload")

    plain = _write_private(tmp_path / "plain.pem", key)
    with pytest.raises(KeyFileError, match="没有加密"):
        open_offline_signer(str(plain), _no_secret)
    for uri in (f"file2:{plain.as_posix()}", "awskms:alias/root", "hv:root"):
        with pytest.raises(KeyFileError, match="只能是加密的 PEM 文件，或者 hsm: 的 URI"):
            open_offline_signer(uri, _no_secret)


@pytest.mark.security
def test_wrong_passphrase_is_not_repeated_in_the_error(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    encrypted = _write_private(tmp_path / "encrypted.pem", key, PASSPHRASE)
    with pytest.raises(KeyFileError, match="口令不对") as caught:
        open_offline_signer(str(encrypted), lambda _name: "test-secret-value-02")
    assert "test-secret-value-02" not in str(caught.value)


def test_dev_keys(tmp_path: Path) -> None:
    """离线的加了密，在线的没有；私钥和公钥配得上；六把各不相同。"""
    directory = tmp_path / "keys"
    names = write_dev_keys(directory, PASSPHRASE)
    assert list(names) == ["root-1", "root-2", "root-3", "targets", "snapshot", "timestamp"]
    key_ids = set()
    for name in names:
        public = read_public_key(str(directory / f"{name}.pub.pem"), _no_secret)
        key_ids.add(public.keyid)
        private = directory / f"{name}.pem"
        if name.startswith("root"):
            assert open_offline_signer(str(private), _secret).public_key.keyid == public.keyid
        else:
            uri = f"file2:{private.as_posix()}"
            assert read_public_key(uri, _no_secret).keyid == public.keyid
    assert len(key_ids) == 6


@pytest.mark.skipif(os.name == "nt", reason="Windows 没有 POSIX 的文件权限")
def test_dev_keys_are_private_files(tmp_path: Path) -> None:
    names = write_dev_keys(tmp_path, PASSPHRASE)
    modes = {stat.S_IMODE((tmp_path / f"{name}.pem").stat().st_mode) for name in names}
    assert modes == {0o600}


@pytest.mark.parametrize("existing", ["targets.pem", "root-3.pub.pem"])
def test_dev_keys_never_overwrite(tmp_path: Path, existing: str) -> None:
    (tmp_path / existing).write_text("原来的", encoding="utf-8")
    with pytest.raises(KeyFileError, match=existing):
        write_dev_keys(tmp_path, PASSPHRASE)
    assert [path.name for path in tmp_path.iterdir()] == [existing], "一个文件也没写"
    assert (tmp_path / existing).read_text(encoding="utf-8") == "原来的"
