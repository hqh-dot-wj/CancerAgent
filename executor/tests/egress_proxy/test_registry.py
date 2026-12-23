"""授权表与隧道（6.2、6.3）：登记、替换、撤销、过期、限额。不用 socket，在哪都能跑。"""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from app.egress_proxy.protocol import RegisterCommand
from app.egress_proxy.registry import (
    GRANT_TTL_MAX_SECONDS,
    Grant,
    LimitReached,
    Limits,
    RegistrationError,
    Registry,
    Tunnel,
)

NOW = 1_000_000.0
WAIT_SECONDS = 5.0
SHORT_SECONDS = 0.05
TOKEN_A = "token-a"
TOKEN_B = "token-b"


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def command(
    token: str,
    execution_id: str = "exec-1",
    *,
    domains: tuple[str, ...] = ("api.example.test",),
    expires_at: float = NOW + 60,
) -> RegisterCommand:
    return RegisterCommand(
        op="register",
        token_sha256=digest(token),
        execution_id=execution_id,
        domains=list(domains),
        expires_at=expires_at,
    )


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class FakeTransport:
    def __init__(self) -> None:
        self.aborted = asyncio.Event()

    def abort(self) -> None:
        self.aborted.set()


def registry(limits: Limits | None = None) -> tuple[Registry, Clock]:
    clock = Clock()
    return Registry(limits, clock=clock), clock


def grant_for(reg: Registry, token: str) -> Grant:
    grant = reg.authenticate(digest(token))
    assert grant is not None
    return grant


def open_with_transport(reg: Registry, grant: Grant) -> tuple[Tunnel, FakeTransport]:
    tunnel = reg.open_tunnel(grant)
    transport = FakeTransport()
    tunnel.attach(transport)
    return tunnel, transport


async def test_register_and_authenticate_by_hash() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A, domains=("api.example.test", "*.example.test")))
    grant = grant_for(reg, TOKEN_A)
    assert grant.execution_id == "exec-1"
    assert grant.domains == ("api.example.test", "*.example.test")
    assert reg.authenticate(digest(TOKEN_B)) is None
    assert digest(TOKEN_A) not in repr(grant)


async def test_registering_again_replaces_the_grant() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A))
    old_tunnel, old_transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    reg.register(command(TOKEN_B, domains=("other.example.test",)))
    assert reg.authenticate(digest(TOKEN_A)) is None
    assert grant_for(reg, TOKEN_B).domains == ("other.example.test",)
    assert old_transport.aborted.is_set()
    assert old_tunnel.reason == "replaced"
    assert reg.grant_count == 1


async def test_a_token_belongs_to_one_execution() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A, "exec-1"))
    with pytest.raises(RegistrationError):
        reg.register(command(TOKEN_A, "exec-2"))
    assert grant_for(reg, TOKEN_A).execution_id == "exec-1"


@pytest.mark.parametrize("offset", [0.0, -1.0, GRANT_TTL_MAX_SECONDS + 1])
async def test_expires_at_must_be_in_the_near_future(offset: float) -> None:
    reg, _ = registry()
    with pytest.raises(RegistrationError):
        reg.register(command(TOKEN_A, expires_at=NOW + offset))
    assert reg.grant_count == 0


async def test_revoke_closes_tunnels_and_unknown_ids_are_fine() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A))
    tunnel, transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    reg.revoke("exec-unknown")
    assert not tunnel.closed
    reg.revoke("exec-1")
    assert tunnel.reason == "revoked"
    assert transport.aborted.is_set()
    assert reg.authenticate(digest(TOKEN_A)) is None
    reg.revoke("exec-1")


async def test_expired_grants_are_dropped_when_looked_up() -> None:
    reg, clock = registry()
    reg.register(command(TOKEN_A, expires_at=NOW + 10))
    tunnel, transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    clock.now = NOW + 10
    assert reg.authenticate(digest(TOKEN_A)) is None
    assert tunnel.reason == "expired"
    assert transport.aborted.is_set()


async def test_expiry_timer_closes_tunnels() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A, expires_at=NOW + SHORT_SECONDS))
    tunnel, transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    await asyncio.wait_for(transport.aborted.wait(), WAIT_SECONDS)
    assert tunnel.reason == "expired"
    assert reg.grant_count == 0


async def test_attaching_to_a_closed_tunnel_aborts_at_once() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A))
    tunnel = reg.open_tunnel(grant_for(reg, TOKEN_A))
    reg.revoke("exec-1")
    late = FakeTransport()
    tunnel.attach(late)
    assert late.aborted.is_set()


async def test_tunnels_per_token() -> None:
    reg, _ = registry(Limits(tunnels_per_token=2))
    reg.register(command(TOKEN_A, "exec-1"))
    reg.register(command(TOKEN_B, "exec-2"))
    grant = grant_for(reg, TOKEN_A)
    first = reg.open_tunnel(grant)
    reg.open_tunnel(grant)
    with pytest.raises(LimitReached) as caught:
        reg.open_tunnel(grant)
    assert caught.value.result == "limit_tunnels"
    reg.open_tunnel(grant_for(reg, TOKEN_B))  # 别的令牌不受影响
    reg.release(first)
    reg.open_tunnel(grant)
    assert reg.tunnel_count == 3


async def test_tunnels_total() -> None:
    reg, _ = registry(Limits(tunnels_total=1))
    reg.register(command(TOKEN_A, "exec-1"))
    reg.register(command(TOKEN_B, "exec-2"))
    reg.open_tunnel(grant_for(reg, TOKEN_A))
    with pytest.raises(LimitReached) as caught:
        reg.open_tunnel(grant_for(reg, TOKEN_B))
    assert caught.value.result == "limit_total"


async def test_bytes_per_token_closes_all_tunnels_of_the_token() -> None:
    reg, _ = registry(Limits(bytes_per_token=100))
    reg.register(command(TOKEN_A))
    grant = grant_for(reg, TOKEN_A)
    first, first_transport = open_with_transport(reg, grant)
    second, second_transport = open_with_transport(reg, grant)
    assert first.account(60, upstream=True)
    assert second.account(40, upstream=False)
    assert not second.account(1, upstream=False)
    assert (first.bytes_up, second.bytes_down) == (60, 40)
    assert first.reason == second.reason == "limit_bytes"
    assert first_transport.aborted.is_set() and second_transport.aborted.is_set()
    with pytest.raises(LimitReached) as caught:
        reg.open_tunnel(grant)
    assert caught.value.result == "limit_bytes"


async def test_idle_tunnels_are_closed() -> None:
    reg, _ = registry(Limits(idle_seconds=SHORT_SECONDS))
    reg.register(command(TOKEN_A))
    tunnel, transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    tunnel.watch_idle()
    await asyncio.wait_for(transport.aborted.wait(), WAIT_SECONDS)
    assert tunnel.reason == "idle"


async def test_data_keeps_a_tunnel_alive() -> None:
    reg, _ = registry(Limits(idle_seconds=0.2))
    reg.register(command(TOKEN_A))
    tunnel, transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    tunnel.watch_idle()
    for _ in range(6):
        await asyncio.sleep(SHORT_SECONDS)
        assert tunnel.account(1, upstream=True)
    assert not tunnel.closed
    await asyncio.wait_for(transport.aborted.wait(), WAIT_SECONDS)
    assert tunnel.reason == "idle"


async def test_released_tunnels_stop_counting_idle_time() -> None:
    reg, _ = registry(Limits(idle_seconds=SHORT_SECONDS))
    reg.register(command(TOKEN_A))
    tunnel, transport = open_with_transport(reg, grant_for(reg, TOKEN_A))
    tunnel.watch_idle()
    reg.release(tunnel)
    await asyncio.sleep(SHORT_SECONDS * 4)
    assert not transport.aborted.is_set()
    assert reg.tunnel_count == 0


async def test_close_all_drops_grants_and_tunnels() -> None:
    reg, _ = registry()
    reg.register(command(TOKEN_A, "exec-1"))
    reg.register(command(TOKEN_B, "exec-2"))
    tunnel_a, _ = open_with_transport(reg, grant_for(reg, TOKEN_A))
    tunnel_b, _ = open_with_transport(reg, grant_for(reg, TOKEN_B))
    reg.close_all("shutdown")
    assert tunnel_a.reason == tunnel_b.reason == "shutdown"
    assert reg.grant_count == 0
