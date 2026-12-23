"""经真的 control.sock 收发命令（6.2）：三种命令，各种坏输入回 ok=false，代理照常工作。

要 Unix socket，标 linux。
"""

from __future__ import annotations

import json
import time

import pytest

from app.egress_proxy.protocol import CONTROL_LINE_MAX_BYTES
from tests.egress_proxy.conftest import MakeProxy
from tests.egress_proxy.support import TOKEN, Harness, control_raw, digest

pytestmark = pytest.mark.linux


def register_command(**overrides: object) -> dict[str, object]:
    command: dict[str, object] = {
        "op": "register",
        "token_sha256": digest(TOKEN),
        "execution_id": "exec-1",
        "domains": ["api.example.test"],
        "expires_at": time.time() + 60,
    }
    command.update(overrides)
    return command


async def test_ping(harness: Harness) -> None:
    assert await harness.control({"op": "ping"}) == {"ok": True}


async def test_register_then_revoke(harness: Harness) -> None:
    assert await harness.control(register_command()) == {"ok": True}
    assert harness.registry.grant_count == 1
    assert (await harness.connect()).status == 200
    assert await harness.control({"op": "revoke", "execution_id": "exec-1"}) == {"ok": True}
    assert harness.registry.grant_count == 0


async def test_revoking_an_unknown_execution_is_ok(harness: Harness) -> None:
    assert await harness.control({"op": "revoke", "execution_id": "exec-unknown"}) == {"ok": True}


async def test_expired_registration_is_refused(harness: Harness) -> None:
    reply = await harness.control(register_command(expires_at=time.time() - 1))
    assert reply["ok"] is False
    assert "expires_at" in reply["error"]
    assert harness.registry.grant_count == 0


@pytest.mark.parametrize(
    "raw",
    [
        b"not json\n",
        b"[]\n",
        b'{"op": "status"}\n',
        b'{"op": "ping", "extra": true}\n',
        json.dumps(register_command(domains=["203.0.113.10"])).encode() + b"\n",
        json.dumps(register_command(token_sha256="00")).encode() + b"\n",
        b'{"op": "ping"}' + b" " * CONTROL_LINE_MAX_BYTES + b"\n",
    ],
)
async def test_bad_commands_get_ok_false(harness: Harness, raw: bytes) -> None:
    reply = json.loads(await control_raw(harness.control_path, raw))
    assert reply["ok"] is False
    assert reply["error"]
    assert digest(TOKEN) not in json.dumps(reply, ensure_ascii=False)
    assert await harness.control({"op": "ping"}) == {"ok": True}


async def test_line_without_newline_then_eof(harness: Harness) -> None:
    raw = await control_raw(harness.control_path, b'{"op": "ping"}', half_close=True)
    assert json.loads(raw) == {"ok": False, "error": "命令不完整：没读到换行"}


async def test_silent_connection_times_out(make_proxy: MakeProxy) -> None:
    harness = await make_proxy(read_seconds=0.2)
    raw = await control_raw(harness.control_path, b"")
    assert json.loads(raw) == {"ok": False, "error": "读命令超时"}
    assert await harness.control({"op": "ping"}) == {"ok": True}


async def test_one_command_per_connection(harness: Harness) -> None:
    raw = await control_raw(harness.control_path, b'{"op": "ping"}\n{"op": "ping"}\n')
    assert raw == b'{"ok": true}\n'
