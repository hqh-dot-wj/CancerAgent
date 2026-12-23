"""令牌和加密（docs/design/store-v1.md 4.2）。

- 会话 id、邀请和设置密码的令牌：32 字节随机数，库里只存 SHA-256；
- TOTP 密钥：AES-256-GCM 加密，密钥用 HKDF 从 STORE_SESSION_SECRET_KEY 派生，AAD 是账号 ID，
  密文挪到别的账号上解不开。
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

TOKEN_BYTES = 32
KEY_BYTES = 32
NONCE_BYTES = 12
CIPHER_PREFIX = "v1:"
_INFO = b"agent-store/secret-box/v1"


class SecretBoxError(Exception):
    """密文损坏、AAD 不符，或者主密钥换了。"""


def new_token() -> str:
    """URL 安全的随机令牌；只在生成时出现一次，库里存 token_hash。"""
    return secrets.token_urlsafe(TOKEN_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SecretBox:
    """用主密钥加密短文本。"""

    def __init__(self, master_key: str) -> None:
        derived = HKDF(algorithm=hashes.SHA256(), length=KEY_BYTES, salt=None, info=_INFO)
        self._cipher = AESGCM(derived.derive(master_key.encode()))

    def seal(self, plaintext: str, *, aad: str) -> str:
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._cipher.encrypt(nonce, plaintext.encode(), aad.encode())
        return CIPHER_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode()

    def open(self, sealed: str, *, aad: str) -> str:
        try:
            encoded = sealed.removeprefix(CIPHER_PREFIX)
            raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
            plaintext = self._cipher.decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], aad.encode())
        except (ValueError, InvalidTag) as exc:
            raise SecretBoxError("密文解不开") from exc
        return plaintext.decode()
