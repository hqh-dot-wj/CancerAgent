"""Redis 会话存储（app.iam.sessions.RedisSessionStore）：FakeAsyncRedis + 可控时钟。"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from app.core.config import Settings
from app.iam.ports import SessionStore
from app.iam.sessions import (
    RedisSessionStore,
    SessionRedisLike,
    session_id_for_token,
    session_key,
    user_index_key,
)
from tests.conftest import FakeAsyncRedis, FakePipeline

IDLE = 3600
ABSOLUTE = 4 * 3600
TOUCH = 60
START = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)


class ManualClock:
    """被测代码（UTC 时间）与 FakeAsyncRedis（单调秒数）共用的可控时钟。"""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return (self.now - START).total_seconds()

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def fake(clock: ManualClock) -> FakeAsyncRedis:
    return FakeAsyncRedis(clock=clock.monotonic)


@pytest.fixture
def store(fake: FakeAsyncRedis, clock: ManualClock) -> RedisSessionStore:
    return _store(fake, clock)


def _store(client: FakeAsyncRedis, clock: ManualClock) -> RedisSessionStore:
    return RedisSessionStore(
        client,
        idle_seconds=IDLE,
        absolute_seconds=ABSOLUTE,
        touch_interval_seconds=TOUCH,
        clock=clock,
    )


async def _forbidden(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("这里不应写 Redis")


class SteppedRedis:
    """包住 FakeAsyncRedis，给每次 Redis 往返编号（事务整体算一次），第 at 次之前先跑 interject。

    替身的命令都不挂起，两个请求的往返不会自然交错；这里显式造出「另一个请求恰好插在第 k 次
    往返之前」。interject 要用直接建在 inner 上的会话存储，它的往返不计数。
    commands 按顺序记下每次往返的命令名，事务记为 exec。
    """

    def __init__(
        self,
        inner: FakeAsyncRedis,
        *,
        at: int = 0,
        interject: Callable[[], Awaitable[object]] = _forbidden,
    ) -> None:
        self._inner = inner
        self._at = at
        self._interject = interject
        self.commands: list[str] = []
        self.interjected = False

    async def _step(self, command: str) -> None:
        self.commands.append(command)
        if len(self.commands) == self._at:
            self.interjected = True
            await self._interject()

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        pipe = self._inner.pipeline(transaction)
        execute = pipe.execute

        async def stepped_execute() -> list[Any]:
            await self._step("exec")
            return await execute()

        pipe.execute = stepped_execute
        return pipe

    def __getattr__(self, name: str) -> Callable[..., Awaitable[Any]]:
        command = getattr(self._inner, name)

        async def stepped(*args: Any, **kwargs: Any) -> Any:
            await self._step(name)
            return await command(*args, **kwargs)

        return stepped


def _stepped_store(client: SteppedRedis, clock: ManualClock) -> RedisSessionStore:
    return RedisSessionStore(
        cast(SessionRedisLike, client),
        idle_seconds=IDLE,
        absolute_seconds=ABSOLUTE,
        touch_interval_seconds=TOUCH,
        clock=clock,
    )


async def _round_trips(run: Callable[[RedisSessionStore], Awaitable[object]]) -> int:
    """在「u1 已有一个会话」的初始状态上数一遍 run 要几次往返。"""
    clock = ManualClock()
    fake = FakeAsyncRedis(clock=clock.monotonic)
    await _store(fake, clock).create_session("u1", ip=None, user_agent=None)
    counter = SteppedRedis(fake)
    await run(_stepped_store(counter, clock))
    return len(counter.commands)


# ---------------------------------------------------------------- 创建与解析


@pytest.mark.unit
async def test_create_session_stores_only_digest(
    store: RedisSessionStore, fake: FakeAsyncRedis
) -> None:
    token, record = await store.create_session("u1", ip="10.0.0.1", user_agent="UA/1.0")

    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    assert record.session_id == hashlib.sha256(token.encode()).hexdigest()
    assert record.session_id == session_id_for_token(token)
    assert (record.user_id, record.ip, record.user_agent) == ("u1", "10.0.0.1", "UA/1.0")
    assert record.created_at == record.last_seen_at == START

    key = session_key(record.session_id)
    assert key == f"iam:sess:{record.session_id}"
    raw = await fake.get(key)
    assert raw is not None
    stored = json.loads(raw)
    assert set(stored) == {"user_id", "created_at", "last_seen_at", "ip", "user_agent"}
    assert datetime.fromisoformat(stored["created_at"]) == START
    # 原始令牌只交给调用方（写 Cookie），Redis 的键和值里都没有
    assert all(token not in k and token not in v for k, v in fake._kv.items())

    assert await fake.ttl(key) == IDLE
    assert await fake.smembers(user_index_key("u1")) == {record.session_id}
    assert await fake.ttl(user_index_key("u1")) == ABSOLUTE

    assert await store.resolve_session(token) == record


@pytest.mark.unit
async def test_ttl_is_capped_by_absolute_lifetime(fake: FakeAsyncRedis, clock: ManualClock) -> None:
    short = RedisSessionStore(fake, idle_seconds=IDLE, absolute_seconds=1800, clock=clock)
    _, record = await short.create_session("u1", ip=None, user_agent=None)
    assert await fake.ttl(session_key(record.session_id)) == 1800


@pytest.mark.unit
async def test_unknown_token_resolves_to_none(store: RedisSessionStore) -> None:
    await store.create_session("u1", ip=None, user_agent=None)
    assert await store.resolve_session("A" * 43) is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "token",
    ["", "short", "x" * 42, "x" * 44, "x" * 10_000, "a" * 42 + "!", "a" * 42 + "\n", "令牌" * 22],
)
async def test_malformed_token_is_rejected_without_lookup(
    store: RedisSessionStore, fake: FakeAsyncRedis, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setattr(fake, "get", _forbidden)
    assert await store.resolve_session(token) is None


# ---------------------------------------------------------------- 过期


@pytest.mark.unit
async def test_idle_timeout_expires_session(store: RedisSessionStore, clock: ManualClock) -> None:
    token, _ = await store.create_session("u1", ip=None, user_agent=None)
    clock.advance(IDLE - 1)
    assert await store.resolve_session(token) is not None  # 这次请求续期
    clock.advance(IDLE - 1)
    assert await store.resolve_session(token) is not None
    clock.advance(IDLE)
    assert await store.resolve_session(token) is None


@pytest.mark.unit
async def test_absolute_lifetime_expires_active_session(
    store: RedisSessionStore, fake: FakeAsyncRedis, clock: ManualClock
) -> None:
    token, record = await store.create_session("u1", ip=None, user_agent=None)
    key = session_key(record.session_id)
    for _ in range(4):  # 每 50 分钟活跃一次，闲置超时一直不触发
        clock.advance(50 * 60)
        assert await store.resolve_session(token) is not None
    # 绝对有效期只剩 40 分钟，续期后的 TTL 不超过它
    assert await fake.ttl(key) == ABSOLUTE - 200 * 60

    clock.advance(ABSOLUTE - 200 * 60 - 1)
    assert await store.resolve_session(token) is not None
    assert await fake.ttl(key) == 1
    clock.advance(1)
    assert await store.resolve_session(token) is None


@pytest.mark.unit
@pytest.mark.parametrize("scenario", ["idle", "absolute"])
async def test_expiry_is_checked_against_record_even_if_key_survives(
    clock: ManualClock, scenario: str
) -> None:
    # Redis 用真实时间，键不会到期；只拨被测代码的时钟，验证读出后按记录时间判定
    fake = FakeAsyncRedis()
    store = _store(fake, clock)
    token, record = await store.create_session("u1", ip=None, user_agent=None)
    if scenario == "idle":
        clock.advance(IDLE)
    else:
        for _ in range(4):
            clock.advance(50 * 60)
            assert await store.resolve_session(token) is not None
        clock.advance(ABSOLUTE - 200 * 60)  # 才闲置 40 分钟，但已满绝对有效期

    assert await store.resolve_session(token) is None
    assert await fake.exists(session_key(record.session_id)) == 0
    assert await fake.smembers(user_index_key("u1")) == set()


# ---------------------------------------------------------------- 续期节流


@pytest.mark.unit
async def test_touch_is_throttled(
    store: RedisSessionStore, fake: FakeAsyncRedis, clock: ManualClock
) -> None:
    token, record = await store.create_session("u1", ip=None, user_agent=None)
    key = session_key(record.session_id)
    raw_before = await fake.get(key)

    clock.advance(TOUCH - 1)
    resolved = await store.resolve_session(token)
    assert resolved is not None and resolved.last_seen_at == START
    assert await fake.get(key) == raw_before  # 没写回
    assert await fake.ttl(key) == IDLE - (TOUCH - 1)

    clock.advance(1)
    resolved = await store.resolve_session(token)
    assert resolved is not None
    assert resolved.last_seen_at == START + timedelta(seconds=TOUCH)
    assert resolved.created_at == START
    assert await fake.ttl(key) == IDLE
    raw_after = await fake.get(key)
    assert raw_after is not None
    assert datetime.fromisoformat(json.loads(raw_after)["last_seen_at"]) == clock.now


@pytest.mark.unit
async def test_touch_does_not_resurrect_concurrently_revoked_session(clock: ManualClock) -> None:
    class RevokedRightAfterRead(FakeAsyncRedis):
        async def get(self, name: str) -> str | None:
            value = await super().get(name)
            await self.delete(name)  # 模拟读完之后另一个请求把会话吊销了
            return value

    fake = RevokedRightAfterRead(clock=clock.monotonic)
    store = _store(fake, clock)
    token, record = await store.create_session("u1", ip=None, user_agent=None)
    clock.advance(TOUCH)

    assert await store.resolve_session(token) is None
    assert await fake.exists(session_key(record.session_id)) == 0


# ---------------------------------------------------------------- 吊销


@pytest.mark.unit
async def test_revoke_single_session(store: RedisSessionStore, fake: FakeAsyncRedis) -> None:
    t1, s1 = await store.create_session("u1", ip=None, user_agent=None)
    t2, s2 = await store.create_session("u1", ip=None, user_agent=None)

    assert await store.revoke_session(s1.session_id) is True
    assert await store.resolve_session(t1) is None
    assert await store.resolve_session(t2) is not None
    assert await fake.smembers(user_index_key("u1")) == {s2.session_id}
    assert await store.revoke_session(s1.session_id) is False


@pytest.mark.unit
@pytest.mark.parametrize("bad_id", ["", "user:u1", "A" * 64, "0" * 63, "0" * 65, "../u1"])
async def test_revoke_session_rejects_malformed_id(
    store: RedisSessionStore, fake: FakeAsyncRedis, bad_id: str
) -> None:
    _, record = await store.create_session("u1", ip=None, user_agent=None)
    assert await store.revoke_session(bad_id) is False
    # 不会拼出 iam:sess:user:u1 去删用户索引
    assert await fake.smembers(user_index_key("u1")) == {record.session_id}


@pytest.mark.unit
async def test_revoke_user_sessions_except_current(
    store: RedisSessionStore, fake: FakeAsyncRedis
) -> None:
    created = [await store.create_session("u1", ip=None, user_agent=None) for _ in range(3)]
    other_token, _ = await store.create_session("u2", ip=None, user_agent=None)
    keep_token, keep = created[1]

    assert await store.revoke_user_sessions("u1", except_session_id=keep.session_id) == 2
    assert [await store.resolve_session(t) is not None for t, _ in created] == [False, True, False]
    assert await fake.smembers(user_index_key("u1")) == {keep.session_id}
    assert await store.resolve_session(other_token) is not None

    assert await store.revoke_user_sessions("u1") == 1
    assert await store.resolve_session(keep_token) is None
    assert await fake.exists(user_index_key("u1")) == 0
    assert await store.revoke_user_sessions("u1") == 0
    assert await store.resolve_session(other_token) is not None


@pytest.mark.unit
async def test_create_session_writes_key_and_index_in_one_transaction(clock: ManualClock) -> None:
    """会话键、索引成员、索引过期时间只经同一个 MULTI/EXEC 写入，没有单独的 SET / SADD。"""
    fake = FakeAsyncRedis(clock=clock.monotonic)
    stepped = SteppedRedis(fake)
    token, record = await _stepped_store(stepped, clock).create_session(
        "u1", ip=None, user_agent=None
    )
    assert stepped.commands == ["smembers", "exec"]
    assert await fake.smembers(user_index_key("u1")) == {record.session_id}
    assert await fake.ttl(user_index_key("u1")) == ABSOLUTE
    assert await _store(fake, clock).resolve_session(token) is not None


@pytest.mark.unit
async def test_revoke_all_during_create_never_leaves_an_unrevocable_session() -> None:
    """「全部下线」插在新建会话的任意一次往返之前：之前建好的会话一定被吊销；
    新会话要么这次就被吊销，要么留在索引里、下一次「全部下线」照样找得到。"""

    async def create(store: RedisSessionStore) -> object:
        return await store.create_session("u1", ip=None, user_agent=None)

    total = await _round_trips(create)
    assert total == len(["smembers", "mget", "exec"])
    for at in range(1, total + 1):
        clock = ManualClock()
        fake = FakeAsyncRedis(clock=clock.monotonic)
        plain = _store(fake, clock)
        old_token, _ = await plain.create_session("u1", ip=None, user_agent=None)

        async def revoke_all(store: RedisSessionStore = plain) -> None:
            await store.revoke_user_sessions("u1")

        stepped = SteppedRedis(fake, at=at, interject=revoke_all)
        new_token, _ = await _stepped_store(stepped, clock).create_session(
            "u1", ip=None, user_agent=None
        )
        assert stepped.interjected, at
        assert await plain.resolve_session(old_token) is None, at
        await plain.revoke_user_sessions("u1")
        assert await plain.resolve_session(new_token) is None, at


@pytest.mark.unit
async def test_create_during_revoke_all_stays_revocable() -> None:
    """新登录插在「全部下线」的任意一次往返之前：开始下线前就有的会话一定被吊销；
    新登录可能留下来（它算在下线之后），但一定在索引里，之后照样能吊销。"""

    async def revoke(store: RedisSessionStore) -> object:
        return await store.revoke_user_sessions("u1")

    total = await _round_trips(revoke)
    assert total == len(["smembers", "delete", "srem"])
    for at in range(1, total + 1):
        clock = ManualClock()
        fake = FakeAsyncRedis(clock=clock.monotonic)
        plain = _store(fake, clock)
        existing = [await plain.create_session("u1", ip=None, user_agent=None) for _ in range(2)]
        created: list[str] = []

        async def login(store: RedisSessionStore = plain, out: list[str] = created) -> None:
            token, _ = await store.create_session("u1", ip=None, user_agent=None)
            out.append(token)

        stepped = SteppedRedis(fake, at=at, interject=login)
        await _stepped_store(stepped, clock).revoke_user_sessions("u1")
        assert stepped.interjected, at
        assert [await plain.resolve_session(t) for t, _ in existing] == [None, None], at
        await plain.revoke_user_sessions("u1")
        assert await plain.resolve_session(created[0]) is None, at


@pytest.mark.unit
async def test_revoke_user_sessions_counts_only_live_sessions(
    store: RedisSessionStore, fake: FakeAsyncRedis, clock: ManualClock
) -> None:
    await store.create_session("u1", ip=None, user_agent=None)
    clock.advance(IDLE)  # 键已自然过期，索引里还留着成员
    assert await store.revoke_user_sessions("u1") == 0
    assert await fake.exists(user_index_key("u1")) == 0


# ---------------------------------------------------------------- 列表


@pytest.mark.unit
async def test_list_user_sessions_sorted_by_last_seen_and_read_only(
    store: RedisSessionStore,
    fake: FakeAsyncRedis,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    t1, s1 = await store.create_session("u1", ip="10.0.0.1", user_agent="A")
    clock.advance(600)
    _, s2 = await store.create_session("u1", ip="10.0.0.2", user_agent="B")
    clock.advance(600)
    _, s3 = await store.create_session("u1", ip="10.0.0.3", user_agent="C")
    await store.create_session("u2", ip=None, user_agent=None)
    clock.advance(600)
    await store.resolve_session(t1)  # s1 最近活跃

    listed = await store.list_user_sessions("u1")
    assert [r.session_id for r in listed] == [s1.session_id, s3.session_id, s2.session_id]
    assert [r.ip for r in listed] == ["10.0.0.1", "10.0.0.3", "10.0.0.2"]

    clock.advance(IDLE - 1200)  # s2 闲置满一小时
    for name in ("set", "delete", "sadd", "srem", "expire"):
        monkeypatch.setattr(fake, name, _forbidden)
    listed = await store.list_user_sessions("u1")
    assert [r.session_id for r in listed] == [s1.session_id, s3.session_id]
    assert await store.list_user_sessions("nobody") == []


@pytest.mark.unit
async def test_foreign_and_malformed_index_members_are_ignored(
    store: RedisSessionStore, fake: FakeAsyncRedis
) -> None:
    u2_token, foreign = await store.create_session("u2", ip=None, user_agent=None)
    _, own = await store.create_session("u1", ip=None, user_agent=None)
    await fake.sadd(user_index_key("u1"), foreign.session_id, "user:u2")
    assert [r.session_id for r in await store.list_user_sessions("u1")] == [own.session_id]

    await fake.srem(user_index_key("u1"), foreign.session_id)
    assert await store.revoke_user_sessions("u1") == 1
    # 异常成员不会被拼成 iam:sess:user:u2 删掉别人的索引
    assert await fake.smembers(user_index_key("u2")) == {foreign.session_id}
    assert await store.resolve_session(u2_token) is not None


# ---------------------------------------------------------------- 损坏数据与索引清理


def _payload(**overrides: object) -> str:
    data: dict[str, object] = {
        "user_id": "u1",
        "created_at": "2026-12-20T08:00:00Z",
        "last_seen_at": "2026-12-20T08:00:00Z",
    }
    data.update(overrides)
    return json.dumps(data)


@pytest.mark.unit
@pytest.mark.parametrize(
    "corrupt",
    [
        "not json",
        "[]",
        json.dumps({"user_id": "u1"}),
        _payload(user_id=1),
        _payload(user_id=""),
        _payload(created_at="garbage"),
        _payload(created_at="2026-12-20T08:00:00", last_seen_at="2026-12-20T08:00:00"),  # 无时区
    ],
)
async def test_corrupted_session_is_treated_as_invalid(
    store: RedisSessionStore, fake: FakeAsyncRedis, corrupt: str
) -> None:
    token, record = await store.create_session("u1", ip=None, user_agent=None)
    key = session_key(record.session_id)
    await fake.set(key, corrupt, ex=IDLE)

    assert await store.list_user_sessions("u1") == []
    assert await store.resolve_session(token) is None
    assert await fake.exists(key) == 0  # 损坏的数据直接删掉


@pytest.mark.unit
async def test_create_session_prunes_stale_index_members(
    store: RedisSessionStore, fake: FakeAsyncRedis, clock: ManualClock
) -> None:
    _, expired = await store.create_session("u1", ip=None, user_agent=None)
    clock.advance(IDLE - 600)
    _, corrupted = await store.create_session("u1", ip=None, user_agent=None)
    await fake.set(session_key(corrupted.session_id), "not json", ex=IDLE)
    _, alive = await store.create_session("u1", ip=None, user_agent=None)
    clock.advance(600)  # expired 的键自然过期

    _, newest = await store.create_session("u1", ip=None, user_agent=None)
    assert await fake.smembers(user_index_key("u1")) == {alive.session_id, newest.session_id}
    assert await fake.exists(session_key(corrupted.session_id)) == 0
    assert await fake.ttl(user_index_key("u1")) == ABSOLUTE
    assert expired.session_id not in await fake.smembers(user_index_key("u1"))


# ---------------------------------------------------------------- 装配


@pytest.mark.unit
async def test_from_settings_uses_configured_timeouts(test_settings: Settings) -> None:
    fake = FakeAsyncRedis()
    store: SessionStore = RedisSessionStore.from_settings(fake, test_settings)
    token, record = await store.create_session("u1", ip=None, user_agent=None)
    assert await fake.ttl(session_key(record.session_id)) == test_settings.session_idle_seconds
    assert await fake.ttl(user_index_key("u1")) == test_settings.session_ttl_seconds
    assert await store.resolve_session(token) == record


@pytest.mark.unit
@pytest.mark.parametrize(
    ("idle", "absolute", "touch"),
    [(0, ABSOLUTE, TOUCH), (IDLE, 0, TOUCH), (IDLE, ABSOLUTE, IDLE), (IDLE, ABSOLUTE, -1)],
)
def test_constructor_rejects_invalid_timeouts(idle: int, absolute: int, touch: int) -> None:
    with pytest.raises(ValueError):
        RedisSessionStore(
            FakeAsyncRedis(),
            idle_seconds=idle,
            absolute_seconds=absolute,
            touch_interval_seconds=touch,
        )
