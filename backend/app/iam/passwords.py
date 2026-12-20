"""密码哈希、密码策略与初始密码（设计 3.5）。

- Argon2id（OWASP 推荐参数：19 MiB、2 轮、单线程），存 PHC 字符串，参数随哈希一起保存，
  调参后旧哈希仍能校验，登录成功时用 needs_rehash 判断是否重算。
- 哈希与校验各要几十毫秒 CPU，放进线程执行，不阻塞事件循环。
- 设置与校验前都做 NFKC 归一化：全角与半角、预组合与分解形式的同一个字符得到同一个哈希。
"""

from __future__ import annotations

import asyncio
import functools
import math
import secrets
import string
import unicodedata

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError

ARGON2_MEMORY_COST_KIB = 19456
ARGON2_TIME_COST = 2
ARGON2_PARALLELISM = 1

MAX_PASSWORD_LENGTH = 128
INITIAL_PASSWORD_MIN_LENGTH = 16
# 去掉容易看混的 0 O o 1 l I，口头转告或手抄初始密码时不出错
INITIAL_PASSWORD_ALPHABET = "".join(
    ch for ch in string.digits + string.ascii_letters if ch not in "0Oo1lI"
)
_CHUNK_SIZE = 4
_CHUNK_SEPARATOR = "-"

_DUMMY_SECRET_BYTES = 32
_GENERATE_MAX_ATTEMPTS = 8

_HASHER = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST_KIB,
    parallelism=ARGON2_PARALLELISM,
    type=Type.ID,
)

# 常见弱密码（已转小写，长度都不少于 8：更短的已被最小长度挡住），空白分隔。
# 来源：公开泄露库高频榜与键盘序列，含国内用户常用的拼音、数字谐音组合。
_WEAK_WORDS = """
    12345678 123456789 1234567890 0123456789 01234567 87654321 987654321 9876543210
    0987654321 11111111 111111111 1111111111 00000000 000000000 0000000000 22222222
    66666666 88888888 99999999 12121212 11223344 1122334455 112233445566 11112222
    12341234 12344321 123123123 123321123 1234554321 123454321 123456123456
    123456654321 12345678910 1234567899 123456789987654321 123123123123 123412341234
    123456789012345 1234567890123456 12345678901234567890 147258369 789456123
    123654789 741852963 147852369 963852741 110110110 520520520 5201314520 1314520520
    13145201314 52013145201314 31415926 3141592653 woaini1314 woaini520 woaini521
    woaini123 woaini123456 woaini1314520 iloveyou1314 aini1314 aini1314520 woaiwojia
    wodemima wodemima123 mima123456 nihao123 nihao123456 zhongguo zhongguo123
    beijing123 shanghai shanghai123 dearbook xiazhili qq123456 qq123456789 qwe123456
    123456qq 123456qwe aa123456 aa12345678 aaa123456 abc123456 abc12345678 123456abc
    123456aa a123456789 123456789a 1234567a 12345678a a12345678 a1234567 abc12345
    abcd1234 abcd12345 abcd123456 1234abcd 1234qwer qwer1234 asdf1234 1234asdf
    zxcv1234 a1b2c3d4 a1b2c3d4e5 1a2b3c4d 1a2b3c4d5e password password1 password12
    password123 password1234 password12345 password123456 password12345678
    passwordpassword password! password@123 passw0rd passw0rd1 p@ssw0rd p@ssw0rd1
    p@ssw0rd123 p@ssword pa$$word p@$$w0rd pass1234 pass@123 pass@1234 qwerty12
    qwerty123 qwerty1234 qwertyui qwertyuiop qwertyuiop123 qwertyuiop123456
    qwertyuiopasdfghjkl 1234567890qwertyuiop 1q2w3e4r 1q2w3e4r5t 1q2w3e4r5t6y
    1q2w3e4r5t6y7u8i q1w2e3r4 q1w2e3r4t5 q1w2e3r4t5y6 q1w2e3r4t5y6u7i8 1qaz2wsx
    1qaz2wsx3edc 1qaz2wsx3edc4rfv 1qaz2wsx3edc4rfv5tgb 1qaz@wsx 1qaz@wsx3edc 1qaz!qaz
    1qazxsw2 1qazxsw23edc 1qazxsw23edcvfr4 zaq12wsx zaq1zaq1 zaq12wsxcde3
    zaq12wsxcde34rfv !qaz2wsx !qaz@wsx !qaz@wsx#edc !qaz@wsx#edc$rfv 2wsx3edc
    qazwsxedc qazwsx123 qazwsxedc123 qazwsxedcrfv qazwsxedcrfvtgb qweasdzxc
    qweasdzxc123 qweasd123 123qweasd 123qweasdzxc 1qa2ws3ed asdasdasd qweqweqwe
    asdfghjk asdfghjkl asdfghjkl123 zxcvbnm123 zxcvbnmasdfghjkl asd123456 qwe12345
    abcdefgh abcdefghijklmnop abcdefghijklmnopqrstuvwxyz abcabcabc aaaaaaaa qqqqqqqq
    aaaa1111 iloveyou iloveyou1 iloveyouiloveyou sunshine princess football baseball
    superman starwars whatever trustno1 welcome1 welcome123 welcome@123 letmein1
    letmein123 helloworld hello123 hello123456 computer internet admin123 admin1234
    admin12345 admin123456 admin@123 admin@1234 admin@123456 admin#123 admin123!
    admin888 admin666 admin8888 administrator root1234 root123456 root@123 root@1234
    test1234 test123456 test@123 test@1234 abc@1234 abcd@1234 abc@123456 qwe@1234
    qwe@123456 huawei123 huawei@123 changeme changeme123 changeme_123 system123
    sa123456 guest123 guest1234 user1234 user@123
"""
_WEAK_PASSWORDS: frozenset[str] = frozenset(_WEAK_WORDS.split())


def normalize_password(plain: str) -> str:
    """设置、校验、策略检查共用同一种归一化。"""
    return unicodedata.normalize("NFKC", plain)


async def hash_password(plain: str) -> str:
    return await asyncio.to_thread(_HASHER.hash, normalize_password(plain))


async def verify_password(password_hash: str, plain: str) -> bool:
    """哈希格式非法、不是 Argon2 哈希时返回 False，不抛异常。"""
    return await asyncio.to_thread(_verify_sync, password_hash, normalize_password(plain))


def needs_rehash(password_hash: str) -> bool:
    """哈希参数与当前配置不一致（或无法解析）时为真，登录成功后据此重算。"""
    try:
        return _HASHER.check_needs_rehash(password_hash)
    except ValueError:  # InvalidHashError 是 ValueError 的子类
        return True


async def dummy_verify(plain: str) -> None:
    """用户不存在时也做一次同等代价的校验，避免从响应耗时推断账号是否存在。"""
    await asyncio.to_thread(_dummy_verify_sync, normalize_password(plain))


def _verify_sync(password_hash: str, normalized: str) -> bool:
    try:
        return _HASHER.verify(password_hash, normalized)
    except (VerificationError, InvalidHashError, UnicodeError):
        # UnicodeError：哈希里有非 ASCII 字符，argon2 编码时就会失败
        return False


@functools.cache
def _dummy_hash() -> str:
    # 首次使用时才算（模块导入不付出 Argon2 的代价）；随机明文，任何输入都不可能匹配
    return _HASHER.hash(secrets.token_urlsafe(_DUMMY_SECRET_BYTES))


def _dummy_verify_sync(normalized: str) -> None:
    _verify_sync(_dummy_hash(), normalized)


def password_policy_violation(password: str, *, username: str, min_length: int) -> str | None:
    """返回第一条违规原因（中文短句），合规返回 None。

    按归一化后的字符数计长度；允许空格和中文，不要求字符种类组合。
    与用户名、弱密码表比较时忽略大小写和首尾空白。
    """
    normalized = normalize_password(password)
    if len(normalized) < min_length:
        return f"密码至少需要 {min_length} 个字符"
    if len(normalized) > MAX_PASSWORD_LENGTH:
        return f"密码不能超过 {MAX_PASSWORD_LENGTH} 个字符"
    if len(set(normalized)) == 1:
        return "密码不能全是同一个字符"
    folded = normalized.strip().casefold()
    name_key = normalize_password(username).strip().casefold()
    if name_key and folded == name_key:
        return "密码不能与用户名相同"
    if folded in _WEAK_PASSWORDS:
        return "密码太常见，容易被猜到"
    return None


def generate_initial_password(min_length: int) -> str:
    """生成初始密码：易读字符 4 个一组、用 - 连接，总长不低于 max(min_length, 16)。"""
    target = max(min_length, INITIAL_PASSWORD_MIN_LENGTH)
    # n 组共 n * 4 + (n - 1) 个字符
    groups = math.ceil((target + 1) / (_CHUNK_SIZE + 1))
    if groups * (_CHUNK_SIZE + 1) - 1 > MAX_PASSWORD_LENGTH:
        raise ValueError(f"初始密码长度超出上限 {MAX_PASSWORD_LENGTH}")
    for _ in range(_GENERATE_MAX_ATTEMPTS):
        candidate = _CHUNK_SEPARATOR.join(_random_chunk() for _ in range(groups))
        if password_policy_violation(candidate, username="", min_length=min_length) is None:
            return candidate
    raise RuntimeError("初始密码生成失败")


def _random_chunk() -> str:
    return "".join(secrets.choice(INITIAL_PASSWORD_ALPHABET) for _ in range(_CHUNK_SIZE))
