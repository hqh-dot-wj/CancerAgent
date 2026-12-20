"""密码哈希、密码策略与初始密码（app.iam.passwords）。"""

from __future__ import annotations

import asyncio
import re
import unicodedata

import pytest
from argon2 import PasswordHasher, Type

from app.iam import passwords
from app.iam.passwords import (
    INITIAL_PASSWORD_ALPHABET,
    MAX_PASSWORD_LENGTH,
    dummy_verify,
    generate_initial_password,
    hash_password,
    needs_rehash,
    password_policy_violation,
    verify_password,
)

STRONG = "correct horse battery staple"


# ---------------------------------------------------------------- 哈希与校验


@pytest.mark.unit
async def test_hash_is_argon2id_phc_with_configured_parameters() -> None:
    hashed = await hash_password(STRONG)
    assert hashed.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
    assert await verify_password(hashed, STRONG) is True
    assert await verify_password(hashed, STRONG + "!") is False
    # 每次随机盐，同一明文两次哈希不同
    assert await hash_password(STRONG) != hashed


@pytest.mark.unit
async def test_verify_applies_nfkc_normalization() -> None:
    hashed = await hash_password("ｐａｓｓ　ｗｏｒｄ　２０２６")  # 全角字母、空格、数字
    assert await verify_password(hashed, "pass word 2026") is True

    decomposed = unicodedata.normalize("NFD", "café 密码 très sûr")
    hashed = await hash_password(decomposed)
    assert await verify_password(hashed, unicodedata.normalize("NFC", decomposed)) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_hash",
    [
        "",
        "not-a-hash",
        "$argon2id$garbage",
        "$argon2id$v=19$m=19456,t=2,p=1$c2FsdA$aGFzaA",  # 结构对但摘要错
        "$2b$12$R9h/cIPz0gi.URNNX3kh2OPST9/PgBkqquzi.Ss7KIUgO2t0jWMUW",  # bcrypt
        "$argon2id$v=19$m=19456,t=2,p=1$密码$哈希",  # 非 ASCII
    ],
)
async def test_verify_returns_false_for_malformed_hash(bad_hash: str) -> None:
    assert await verify_password(bad_hash, STRONG) is False


@pytest.mark.unit
async def test_needs_rehash() -> None:
    current = await hash_password(STRONG)
    assert needs_rehash(current) is False

    weaker = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1, type=Type.ID)
    old = weaker.hash(STRONG)
    assert needs_rehash(old) is True
    # 旧参数的哈希仍能校验，登录成功后再重算
    assert await verify_password(old, STRONG) is True

    assert needs_rehash("not-a-hash") is True


@pytest.mark.unit
async def test_hashing_runs_off_the_event_loop() -> None:
    ticks = 0
    done = False

    async def ticker() -> None:
        nonlocal ticks
        while not done:
            ticks += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(ticker())
    await hash_password(STRONG)
    done = True
    await task
    # 哈希若在事件循环线程里同步执行，ticker 在它结束前一次都跑不了
    assert ticks > 0


@pytest.mark.unit
async def test_dummy_verify_uses_one_cached_hash_with_current_parameters() -> None:
    assert await dummy_verify(STRONG) is None
    assert await dummy_verify("另一个尝试") is None
    cached = passwords._dummy_hash()
    assert cached is passwords._dummy_hash()
    assert cached.startswith("$argon2id$")
    assert needs_rehash(cached) is False


# ---------------------------------------------------------------- 密码策略


@pytest.mark.unit
def test_policy_length_bounds() -> None:
    assert password_policy_violation("x7" * 7, username="alice", min_length=15) == (
        "密码至少需要 15 个字符"
    )
    assert password_policy_violation("x7" * 7 + "q", username="alice", min_length=15) is None

    at_limit = ("abc123" * 30)[:MAX_PASSWORD_LENGTH]
    assert password_policy_violation(at_limit, username="alice", min_length=15) is None
    assert password_policy_violation(at_limit + "z", username="alice", min_length=15) == (
        f"密码不能超过 {MAX_PASSWORD_LENGTH} 个字符"
    )


@pytest.mark.unit
def test_policy_counts_characters_after_nfkc() -> None:
    # 中文按字符数计，不按字节数
    assert password_policy_violation("我的密码很长很长", username="alice", min_length=8) is None
    # 「㎒」NFKC 后是 MHz 三个字符
    assert password_policy_violation("㎒" * 3, username="alice", min_length=9) is None
    assert password_policy_violation("㎒" * 2, username="alice", min_length=9) is not None


@pytest.mark.unit
def test_policy_rejects_username_case_insensitively() -> None:
    reason = "密码不能与用户名相同"
    assert password_policy_violation("Zhang.San-2026", username="zhang.san-2026", min_length=8) == (
        reason
    )
    assert password_policy_violation(
        " ZHANG.SAN-2026 ", username="zhang.san-2026", min_length=8
    ) == (reason)
    assert (
        password_policy_violation("zhang.san-2027", username="zhang.san-2026", min_length=8) is None
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "weak",
    [
        "woaini1314",
        "WoAiNi1314",
        "1qaz2wsx3edc",
        "QWERTYUIOP",
        "password123",
        "Admin@123",
        "ｐａｓｓｗｏｒｄ１２３",  # 全角写法归一化后同样命中
        "1qaz2wsx3edc4rfv",
    ],
)
def test_policy_rejects_common_weak_passwords(weak: str) -> None:
    assert password_policy_violation(weak, username="alice", min_length=8) == (
        "密码太常见，容易被猜到"
    )


@pytest.mark.unit
def test_policy_rejects_single_repeated_character() -> None:
    reason = "密码不能全是同一个字符"
    assert password_policy_violation("a" * 20, username="alice", min_length=15) == reason
    assert password_policy_violation("好" * 20, username="alice", min_length=15) == reason
    assert password_policy_violation(" " * 20, username="alice", min_length=15) == reason
    assert password_policy_violation("8" * 8, username="alice", min_length=8) == reason


@pytest.mark.unit
def test_policy_allows_spaces_chinese_and_no_character_classes() -> None:
    assert (
        password_policy_violation("我 爱 吃 四川 火锅 和 小龙虾", username="alice", min_length=15)
        is None
    )
    assert (
        password_policy_violation("onlylowercaseletters", username="alice", min_length=15) is None
    )


@pytest.mark.unit
def test_weak_password_table_is_normalized_and_sized() -> None:
    table = passwords._WEAK_PASSWORDS
    assert 100 <= len(table) <= 300
    assert all(len(entry) >= 8 for entry in table)
    assert all(entry == unicodedata.normalize("NFKC", entry).casefold() for entry in table)
    for required in ("woaini1314", "1qaz2wsx3edc", "qwertyuiop", "88888888", "password123"):
        assert required in table
    assert "admin@123" in table


# ---------------------------------------------------------------- 初始密码


@pytest.mark.unit
@pytest.mark.parametrize("min_length", [8, 15, 16, 17, 20, 31, 64])
def test_initial_password_shape_and_policy(min_length: int) -> None:
    password = generate_initial_password(min_length)
    chunk = f"[{re.escape(INITIAL_PASSWORD_ALPHABET)}]{{4}}"
    assert re.fullmatch(rf"{chunk}(-{chunk})+", password)
    assert len(password) >= max(min_length, 16)
    assert len(password) <= MAX_PASSWORD_LENGTH
    assert not set("0Oo1lI") & set(password)
    assert password_policy_violation(password, username="alice", min_length=min_length) is None


@pytest.mark.unit
def test_initial_password_alphabet_and_randomness() -> None:
    assert len(INITIAL_PASSWORD_ALPHABET) == 56
    assert not set("0Oo1lI") & set(INITIAL_PASSWORD_ALPHABET)
    samples = {generate_initial_password(15) for _ in range(20)}
    assert len(samples) == 20


@pytest.mark.unit
def test_initial_password_rejects_impossible_length() -> None:
    with pytest.raises(ValueError):
        generate_initial_password(MAX_PASSWORD_LENGTH)
