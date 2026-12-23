"""从 Claude Code 的执行记录里找：接下来要跑的测试，是不是同一个代理刚跑通过的。

供 full_check_guard.py 调用。执行记录是 JSONL，主代理的路径在钩子事件的 transcript_path 里，
子代理的在旁边的 <会话>/subagents/agent-<id>.jsonl。只读文件末尾一段，从新到旧找。
记录的格式没有写进官方文档，以后可能变：看不懂的行跳过，找不到结果就当没跑过，由调用方放行。
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from full_check_rules import targeted_files

TAIL_BYTES = 16 * 1024 * 1024  # 最忙的时候也够装下半小时
AGENT_ID = "agent_id"  # 只有子代理触发的事件里有
RESULT_MARK = b'"tool_result"'
USE_MARK = b'"tool_use"'
CASE_MARK = "::"
PASSED = re.compile(r"\b[1-9]\d* passed\b")
FAILED = re.compile(r"\b[1-9]\d* (failed|errors?)\b")

Json = dict[str, object]


@dataclass(frozen=True)
class Outcome:
    """一条命令的结果。clean：有「N passed」，没有失败、报错，也没被钩子拦下。"""

    finished: float
    prompt: object
    clean: bool


@dataclass(frozen=True)
class Ran:
    """一条已经有结果的 shell 命令。"""

    command: str
    cwd: str
    outcome: Outcome


def transcript_of(event: Mapping[str, object]) -> Path | None:
    raw, agent = event.get("transcript_path"), event.get(AGENT_ID)
    if not isinstance(raw, str) or not raw:
        return None
    path = Path(raw)
    if not isinstance(agent, str) or agent in path.stem:
        return path
    return path.with_suffix("") / "subagents" / f"agent-{agent}.jsonl"


def last_clean_pass(
    history: Iterable[Ran], files: frozenset[str], root: str, *, prompt: object
) -> float | None:
    """files 最近一次都是通过的，返回其中最早那次的结束时间；有一个没跑过或没通过，返回 None。

    换了一条用户消息（prompt 不同）算另一件活，之前的结果不算。history 从新到旧。
    """
    pending, finished = set(files), []
    for ran in history:
        ran_files = targeted_files(ran.command, ran.cwd, root)
        covered = {name for name in pending if _covers(ran_files, name)}
        if not covered:
            continue
        if not ran.outcome.clean or ran.outcome.prompt != prompt:
            return None
        finished.append(ran.outcome.finished)
        pending -= covered
        if not pending:
            return min(finished)
    return None


def _covers(ran_files: frozenset[str], name: str) -> bool:
    """整个文件跑过，也就跑过它里面的用例；反过来不算。"""
    return name in ran_files or name.partition(CASE_MARK)[0] in ran_files


def commands_since(path: Path, since: float) -> Iterator[Ran]:
    """since 之后已经有结果的 shell 命令，从新到旧。"""
    outcomes: dict[object, Outcome] = {}
    for item in _items(path):
        when = _timestamp(item)
        if when is not None and when < since:
            return
        for block in _blocks(item):
            if block.get("type") == "tool_result" and when is not None:
                outcomes[block.get("tool_use_id")] = _outcome(item, block, when)
            elif block.get("id") in outcomes:
                yield from _ran(item, block, outcomes[block.get("id")])


def _ran(item: Json, block: Json, outcome: Outcome) -> Iterator[Ran]:
    given, cwd = block.get("input"), item.get("cwd")
    command = given.get("command") if isinstance(given, dict) else None
    if isinstance(command, str) and isinstance(cwd, str):
        yield Ran(command=command, cwd=cwd, outcome=outcome)


def _outcome(item: Json, block: Json, finished: float) -> Outcome:
    text = _text(block.get("content"))
    clean = not block.get("is_error") and PASSED.search(text) and not FAILED.search(text)
    return Outcome(finished=finished, prompt=item.get("promptId"), clean=bool(clean))


def _text(content: object) -> str:
    """工具结果的原文：一段字符串，或若干个 text 块。"""
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else []
    return "\n".join(str(block.get("text", "")) for block in blocks if isinstance(block, dict))


# ---------------------------------------------------------------- 读文件


def _items(path: Path) -> Iterator[Json]:
    """文件末尾的记录，从新到旧；只解析含工具调用或结果的行。"""
    for line in reversed(_tail(path).splitlines()):
        if RESULT_MARK not in line and USE_MARK not in line:
            continue
        try:
            item = json.loads(line)
        except ValueError:  # 截断的第一行，或正在写的最后一行
            continue
        if isinstance(item, dict):
            yield item


def _tail(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - TAIL_BYTES))
            return handle.read()
    except OSError:
        return b""


def _blocks(item: Json) -> list[Json]:
    message = item.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    blocks = content if isinstance(content, list) else []
    return [block for block in blocks if isinstance(block, dict)]


def _timestamp(item: Json) -> float | None:
    raw = item.get("timestamp")
    try:
        return datetime.fromisoformat(raw).timestamp() if isinstance(raw, str) else None
    except ValueError:
        return None
