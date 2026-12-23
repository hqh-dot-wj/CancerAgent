"""控制 socket（docs/design/executor-v1.md 6.2）：executor 登记、撤销授权，探活。

一个连接一条命令：读一行 JSON（连换行不超过 CONTROL_LINE_MAX_BYTES），回一行 ControlReply，
然后关连接。行太长、不是 JSON、字段不对都回 ok=false，进程不崩。
字段要正好是 protocol.py 里写的那几个；回复和日志里不带令牌的哈希。
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from typing import NoReturn

from app.egress_proxy.policy import pattern_allowed
from app.egress_proxy.protocol import (
    CONTROL_LINE_MAX_BYTES,
    CONTROL_TIMEOUT_SECONDS,
    ControlCommand,
    ControlReply,
    PingCommand,
    RegisterCommand,
    RevokeCommand,
)
from app.egress_proxy.registry import RegistrationError, Registry
from app.egress_proxy.relay import shut

logger = logging.getLogger(__name__)

LINE_END = b"\n"
DOMAINS_MAX = 20  # 同 executor 的校验（6.3）
HASH_PATTERN = re.compile(r"[0-9a-f]{64}")
EXECUTION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
REGISTER_KEYS = frozenset({"op", "token_sha256", "execution_id", "domains", "expires_at"})
REVOKE_KEYS = frozenset({"op", "execution_id"})
PING_KEYS = frozenset({"op"})


class CommandError(ValueError):
    """命令不合规。消息回给 executor 记日志，不带令牌的哈希。"""


def parse_command(line: bytes) -> ControlCommand:
    """解析一行命令（含末尾的换行）。"""
    if len(line) > CONTROL_LINE_MAX_BYTES:
        raise CommandError("命令超过长度上限")
    try:
        value = json.loads(line, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise CommandError("命令不是合法的 JSON") from None
    if not isinstance(value, dict):
        raise CommandError("命令不是 JSON 对象")
    op = value.get("op")
    if op == "register":
        return _register(value)
    if op == "revoke":
        _exact_keys(value, REVOKE_KEYS)
        return RevokeCommand(op="revoke", execution_id=_execution_id(value["execution_id"]))
    if op == "ping":
        _exact_keys(value, PING_KEYS)
        return PingCommand(op="ping")
    raise CommandError("不认识的命令")


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"不接受 {name}")


def _exact_keys(value: dict[str, object], keys: frozenset[str]) -> None:
    if value.keys() != keys:
        raise CommandError(f"字段应为 {', '.join(sorted(keys))}")


def _execution_id(value: object) -> str:
    if not isinstance(value, str) or not EXECUTION_ID_PATTERN.fullmatch(value):
        raise CommandError("execution_id 不合规")
    return value


def _register(value: dict[str, object]) -> RegisterCommand:
    _exact_keys(value, REGISTER_KEYS)
    digest = value["token_sha256"]
    if not isinstance(digest, str) or not HASH_PATTERN.fullmatch(digest):
        raise CommandError("token_sha256 要是 64 位小写 hex")
    return RegisterCommand(
        op="register",
        token_sha256=digest,
        execution_id=_execution_id(value["execution_id"]),
        domains=_domains(value["domains"]),
        expires_at=_expires_at(value["expires_at"]),
    )


def _domains(value: object) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > DOMAINS_MAX:
        raise CommandError(f"domains 要是 1–{DOMAINS_MAX} 个域名的数组")
    if not all(isinstance(item, str) and pattern_allowed(item) for item in value):
        raise CommandError("domains 里有不合规的域名")
    return list(dict.fromkeys(value))


def _expires_at(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise CommandError("expires_at 要是数字")
    try:
        expires_at = float(value)
    except OverflowError:
        raise CommandError("expires_at 不合规") from None
    if not math.isfinite(expires_at):
        raise CommandError("expires_at 不合规")
    return expires_at


def encode_reply(reply: ControlReply) -> bytes:
    return json.dumps(reply).encode("ascii") + LINE_END


class ControlHandler:
    """控制 socket 上的连接。"""

    def __init__(
        self, registry: Registry, *, read_seconds: float = CONTROL_TIMEOUT_SECONDS
    ) -> None:
        self._registry = registry
        self._read_seconds = read_seconds

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            reply = await self._reply(reader)
            writer.write(encode_reply(reply))
            await writer.drain()
        except Exception as exc:
            logger.warning("控制连接出错：%s", type(exc).__name__)
        finally:
            shut(writer)

    async def _reply(self, reader: asyncio.StreamReader) -> ControlReply:
        try:
            command = parse_command(await self._read_line(reader))
            self._apply(command)
        except (CommandError, RegistrationError) as exc:
            logger.warning("控制命令被拒：%s", exc)
            return ControlReply(ok=False, error=str(exc))
        return ControlReply(ok=True)

    async def _read_line(self, reader: asyncio.StreamReader) -> bytes:
        try:
            async with asyncio.timeout(self._read_seconds):
                return await reader.readuntil(LINE_END)
        except asyncio.LimitOverrunError:
            raise CommandError("命令超过长度上限") from None
        except asyncio.IncompleteReadError:
            raise CommandError("命令不完整：没读到换行") from None
        except TimeoutError:
            raise CommandError("读命令超时") from None

    def _apply(self, command: ControlCommand) -> None:
        if command["op"] == "register":
            self._registry.register(command)
            logger.info(
                "登记出网授权 execution_id=%s domains=%s",
                command["execution_id"],
                ",".join(command["domains"]),
            )
        elif command["op"] == "revoke":
            self._registry.revoke(command["execution_id"])
            logger.info("撤销出网授权 execution_id=%s", command["execution_id"])
