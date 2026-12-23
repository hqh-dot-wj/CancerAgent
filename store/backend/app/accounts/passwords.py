"""密码的哈希和校验（docs/design/store-v1.md 4.2）。

argon2id，参数用 OWASP 的推荐值（19 MiB、2 轮、单线程），和平台一样。参数随哈希一起存：改了参数，
旧的哈希照样能校验，登录成功时用 needs_rehash 判断要不要重算。每次要几十毫秒 CPU，放到线程里做。
"""

from __future__ import annotations

import asyncio
import functools
import unicodedata

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

from app.crypto import new_token

MEMORY_COST_KIB = 19456
TIME_COST = 2
PARALLELISM = 1
_HASHER = PasswordHasher(
    time_cost=TIME_COST, memory_cost=MEMORY_COST_KIB, parallelism=PARALLELISM, type=Type.ID
)


async def hash_password(plain: str) -> str:
    return await asyncio.to_thread(_HASHER.hash, _encode(plain))


async def verify_password(password_hash: str | None, plain: str) -> bool:
    """password_hash 为空（没有这个邮箱、还没设密码）时结果总是不对，花的时间一样。"""
    return await asyncio.to_thread(_verify, password_hash, _encode(plain))


def needs_rehash(password_hash: str) -> bool:
    return _HASHER.check_needs_rehash(password_hash)


def _encode(plain: str) -> bytes:
    """同一个字符的全角和半角、组合和分解写法算一样：换个输入法也能登录。

    surrogatepass：JSON 里能写出孤立的代理字符，当成普通的错密码，不能在编码时出错。
    """
    return unicodedata.normalize("NFKC", plain).encode("utf-8", "surrogatepass")


def _verify(password_hash: str | None, encoded: bytes) -> bool:
    try:
        _HASHER.verify(password_hash or _dummy_hash(), encoded)
    except (VerificationError, InvalidHashError):
        return False
    return password_hash is not None


@functools.cache
def _dummy_hash() -> str:
    """随机明文的哈希，什么密码都对不上。"""
    return _HASHER.hash(new_token())
