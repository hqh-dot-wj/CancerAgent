"""信封加密（AES-256-GCM）、主密钥版本轮换、API Key 哈希与敏感信息脱敏。

对齐 docs/architecture.md 第 8.2、8.6、12.1 节：
- 每条敏感凭据使用随机 256-bit DEK 做 AES-256-GCM 加密，DEK 再由对应版本主密钥派生的 KEK 加密；
- 密文携带主密钥版本号，支持后台按版本平滑轮换；
- 任何密文损坏、AAD 不匹配或未知版本号一律抛出 CryptoError（出错就拒绝）；
- 提供统一的日志/工具输出敏感字段与已知密钥值脱敏工具。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from collections.abc import Iterable, Mapping
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ENVELOPE_PREFIX = "enc:v1"
REDACTED = "***REDACTED***"
DEFAULT_SENSITIVE_FIELD_KEYWORDS: frozenset[str] = frozenset(
    {
        "api_key",
        "apikey",
        "secret",
        "token",
        "password",
        "passwd",
        "authorization",
        "cookie",
        "private_key",
        "access_key",
        "client_secret",
    }
)


class CryptoError(Exception):
    """加密、解密或密钥环校验异常。"""


def _derive_kek(master_secret: str, version: int) -> bytes:
    """用 HKDF-SHA256 从主密钥派生定长 32 字节 KEK。"""
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=f"agent-platform-kek-v{version}".encode(),
        info=b"envelope-encryption-kek",
    )
    return hkdf.derive(master_secret.encode("utf-8"))


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text.encode("ascii"))
    except Exception as exc:
        raise CryptoError("密文 Base64 解码失败") from exc


class EnvelopeCipher:
    """基于 AES-256-GCM 的多版本信封加密器。"""

    def __init__(self, *, active_version: int, key_ring: Mapping[int, str]) -> None:
        if active_version not in key_ring:
            raise CryptoError(f"活跃主密钥版本 {active_version} 不在密钥环中")
        self._active_version = active_version
        self._keks: dict[int, bytes] = {
            ver: _derive_kek(secret, ver) for ver, secret in key_ring.items()
        }

    @property
    def active_version(self) -> int:
        return self._active_version

    def encrypt(self, plaintext: str, *, aad: str = "") -> str:
        """使用随机 DEK + 当前活跃 KEK 加密明文，返回版本化密文串。"""
        dek = os.urandom(32)
        dek_nonce = os.urandom(12)
        data_nonce = os.urandom(12)
        aad_bytes = aad.encode("utf-8") if aad else None

        wrapped_dek = AESGCM(self._keks[self._active_version]).encrypt(
            dek_nonce,
            dek,
            f"v{self._active_version}".encode(),
        )
        ciphertext = AESGCM(dek).encrypt(data_nonce, plaintext.encode("utf-8"), aad_bytes)

        return (
            f"{ENVELOPE_PREFIX}:{self._active_version}:"
            f"{_b64e(dek_nonce + wrapped_dek)}:{_b64e(data_nonce + ciphertext)}"
        )

    def decrypt(self, token: str, *, aad: str = "") -> str:
        """解析版本化密文并解密，任意篡改或 AAD 不符均直接抛错。"""
        parts = token.split(":")
        if len(parts) != 5 or f"{parts[0]}:{parts[1]}" != ENVELOPE_PREFIX:
            raise CryptoError("密文格式不合法")

        try:
            version = int(parts[2])
        except ValueError as exc:
            raise CryptoError("密文主密钥版本号非法") from exc

        kek = self._keks.get(version)
        if kek is None:
            raise CryptoError(f"缺少主密钥版本 {version}，无法解密")

        wrapped_blob = _b64d(parts[3])
        data_blob = _b64d(parts[4])
        if len(wrapped_blob) <= 12 or len(data_blob) <= 12:
            raise CryptoError("密文载荷长度不合法")

        dek_nonce, wrapped_dek = wrapped_blob[:12], wrapped_blob[12:]
        data_nonce, ciphertext = data_blob[:12], data_blob[12:]
        aad_bytes = aad.encode("utf-8") if aad else None

        try:
            dek = AESGCM(kek).decrypt(dek_nonce, wrapped_dek, f"v{version}".encode())
            plaintext_bytes = AESGCM(dek).decrypt(data_nonce, ciphertext, aad_bytes)
        except InvalidTag as exc:
            raise CryptoError("密文完整性校验失败（数据已篡改或上下文不匹配）") from exc

        return plaintext_bytes.decode("utf-8")

    def extract_version(self, token: str) -> int:
        parts = token.split(":")
        if len(parts) != 5 or f"{parts[0]}:{parts[1]}" != ENVELOPE_PREFIX:
            raise CryptoError("密文格式不合法")
        try:
            return int(parts[2])
        except ValueError as exc:
            raise CryptoError("密文主密钥版本号非法") from exc

    def needs_rotation(self, token: str) -> bool:
        return self.extract_version(token) != self._active_version

    def rotate(self, token: str, *, aad: str = "") -> str:
        """将旧版本主密钥加密的密文重加密为当前活跃版本。"""
        plaintext = self.decrypt(token, aad=aad)
        return self.encrypt(plaintext, aad=aad)


def hash_api_key(raw_key: str) -> str:
    """计算 API Key 的 SHA-256 十六进制摘要（数据库只存哈希与前缀）。"""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_api_key(raw_key: str, expected_hash: str) -> bool:
    """常量时间比对 API Key 哈希，防止时序侧信道攻击。"""
    return hmac.compare_digest(hash_api_key(raw_key), expected_hash)


def _is_sensitive_key(key: str, extra_fields: frozenset[str]) -> bool:
    lowered = key.lower()
    if lowered in extra_fields:
        return True
    return any(kw in lowered for kw in DEFAULT_SENSITIVE_FIELD_KEYWORDS)


def redact_text(text: str, known_secrets: Iterable[str] = ()) -> str:
    """将文本中出现的已知明文密钥替换为掩码。"""
    result = text
    for secret in known_secrets:
        if secret and len(secret) >= 6 and secret in result:
            result = result.replace(secret, REDACTED)
    return result


def redact_value(
    value: Any,
    *,
    known_secrets: Iterable[str] = (),
    sensitive_fields: Iterable[str] = (),
) -> Any:
    """递归脱敏字典/列表/字符串中的敏感字段（含包清单 x-secret 字段）和已知密钥值。"""
    secrets_tuple = tuple(s for s in known_secrets if s and len(s) >= 6)
    extra_fields = frozenset(f.lower() for f in sensitive_fields)

    if isinstance(value, str):
        return redact_text(value, secrets_tuple)
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str, extra_fields):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = redact_value(
                    v,
                    known_secrets=secrets_tuple,
                    sensitive_fields=extra_fields,
                )
        return sanitized
    if isinstance(value, list):
        return [
            redact_value(item, known_secrets=secrets_tuple, sensitive_fields=extra_fields)
            for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            redact_value(item, known_secrets=secrets_tuple, sensitive_fields=extra_fields)
            for item in value
        )
    return value
