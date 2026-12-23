"""控制命令的解析（6.2）：三种命令的形状和各种坏输入。纯函数，在哪都能跑。

经真的 control.sock 收发的测试在 test_control_linux.py。
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from app.egress_proxy.control import CommandError, encode_reply, parse_command
from app.egress_proxy.protocol import CONTROL_LINE_MAX_BYTES

HASH = "ab" * 32
EXPIRES_AT = time.time() + 60


def line(value: object) -> bytes:
    return json.dumps(value).encode() + b"\n"


def register(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "op": "register",
        "token_sha256": HASH,
        "execution_id": "0123456789abcdef0123456789abcdef",
        "domains": ["api.example.test", "*.example.test"],
        "expires_at": EXPIRES_AT,
    }
    value.update(overrides)
    return value


def test_register() -> None:
    assert parse_command(line(register())) == register()


def test_register_accepts_integer_times_and_drops_duplicate_domains() -> None:
    parsed = parse_command(line(register(expires_at=2_000_000_000, domains=["a.example.test"] * 2)))
    assert parsed == register(expires_at=2_000_000_000.0, domains=["a.example.test"])


def test_revoke_and_ping() -> None:
    assert parse_command(line({"op": "revoke", "execution_id": "exec-1"})) == {
        "op": "revoke",
        "execution_id": "exec-1",
    }
    assert parse_command(b'{"op": "ping"}\n') == {"op": "ping"}


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\n",
        b"not json\n",
        b"[1, 2]\n",
        b'"ping"\n',
        b'{"op": "ping"\n',
        b"\xff\xfe\n",
        b"[" * 60_000 + b"\n",  # 不超长，但嵌套太深
        line({"op": "status"}),
        line({"op": "ping", "extra": 1}),
        line({"op": "revoke"}),
        line({"op": "revoke", "execution_id": ""}),
        line({"op": "revoke", "execution_id": "bad id"}),
        line({"op": "revoke", "execution_id": "x" * 129}),
        line({"op": "revoke", "execution_id": 1}),
        line(register(token_sha256=HASH.upper())),
        line(register(token_sha256=HASH[:-1])),
        line(register(token_sha256=None)),
        line(register(domains=[])),
        line(register(domains="api.example.test")),
        line(register(domains=["203.0.113.10"])),
        line(register(domains=["*.*.example.test"])),
        line(register(domains=["API.example.test"])),
        line(register(domains=[1])),
        line(register(domains=[f"h{i}.example.test" for i in range(21)])),
        line(register(expires_at="soon")),
        line(register(expires_at=True)),
        line(register(expires_at=None)),
        b'{"op": "register", "token_sha256": "%s", "execution_id": "e", '
        b'"domains": ["a.example.test"], "expires_at": NaN}\n' % HASH.encode(),
        b'{"op": "register", "token_sha256": "%s", "execution_id": "e", '
        b'"domains": ["a.example.test"], "expires_at": 1e400}\n' % HASH.encode(),
        b'{"op": "register", "token_sha256": "%s", "execution_id": "e", '
        b'"domains": ["a.example.test"], "expires_at": 1%s}\n' % (HASH.encode(), b"0" * 400),
        line({**register(), "extra": 1}),
        line({key: value for key, value in register().items() if key != "domains"}),
    ],
)
def test_bad_commands_are_rejected(raw: bytes) -> None:
    with pytest.raises(CommandError) as caught:
        parse_command(raw)
    assert HASH not in str(caught.value)


def test_line_limit_counts_the_newline() -> None:
    padding = CONTROL_LINE_MAX_BYTES - len(b'{"op": "ping"}\n')
    exact = b'{"op": "ping"}' + b" " * padding + b"\n"
    assert len(exact) == CONTROL_LINE_MAX_BYTES
    assert parse_command(exact) == {"op": "ping"}
    with pytest.raises(CommandError):
        parse_command(b'{"op": "ping"}' + b" " * (padding + 1) + b"\n")


def test_reply_is_one_line_of_json() -> None:
    assert encode_reply({"ok": True}) == b'{"ok": true}\n'
    reply = encode_reply({"ok": False, "error": "expires_at 已经过了"})
    assert reply.endswith(b"\n") and reply.count(b"\n") == 1
    assert json.loads(reply) == {"ok": False, "error": "expires_at 已经过了"}
