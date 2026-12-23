"""令牌和 SecretBox（docs/design/store-v1.md 4.2）。"""

from __future__ import annotations

import pytest

from app.crypto import SecretBox, SecretBoxError, new_token, token_hash

pytestmark = pytest.mark.unit
MASTER = "test-secret-value-01-test-secret-value-01"


def test_token_hash_is_stable_and_hides_token() -> None:
    token = new_token()
    assert token != new_token()
    assert token_hash(token) == token_hash(token)
    assert token not in token_hash(token)


def test_secret_box_round_trip_uses_fresh_nonce() -> None:
    box = SecretBox(MASTER)
    first = box.seal("JBSWY3DPEHPK3PXP", aad="acc_1")
    assert first != box.seal("JBSWY3DPEHPK3PXP", aad="acc_1")
    assert box.open(first, aad="acc_1") == "JBSWY3DPEHPK3PXP"


@pytest.mark.parametrize(
    ("key", "aad", "suffix"),
    [
        (MASTER, "acc_2", ""),
        ("another-secret-value-another-secret-value", "acc_1", ""),
        (MASTER, "acc_1", "AAAA"),
    ],
    ids=["别的账号", "换了主密钥", "密文被改"],
)
def test_secret_box_rejects(key: str, aad: str, suffix: str) -> None:
    sealed = SecretBox(MASTER).seal("JBSWY3DPEHPK3PXP", aad="acc_1") + suffix
    with pytest.raises(SecretBoxError):
        SecretBox(key).open(sealed, aad=aad)


def test_secret_box_rejects_garbage() -> None:
    with pytest.raises(SecretBoxError):
        SecretBox(MASTER).open("v1:不是密文", aad="acc_1")
