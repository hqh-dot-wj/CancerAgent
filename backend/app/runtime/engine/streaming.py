"""回复节点的流式转发（docs/design/agent-v1.md 第 14.6 节），全在一个进程里。

- TextTap 是分接口：智能体、大模型、技能节点经 ctx.stream_text 同步写入文本增量，回复节点异步读出。
  读的一方从头读起，先拿到已经写进来的，再跟着往下读，连着到达的几段合成一段，免得一段一条事件。
- AnswerSequencer 管多个回复节点的先后：按执行计划排好的顺序，排在前面的回复节点结束或被跳过之前，
  后面的只缓冲、不推送。记下的全文只算推送出去的：运行中途失败、取消时，留下的是用户看到的部分。
  暂停时把已推送的和还在缓冲的存进 run.state，恢复时放回去（snapshot、restore）。
- 提前开始的回复节点从 ctx.answer_stream() 拿到 AnswerStream；这是引擎的 NodeContext 额外提供的，
  不在共用的协议里，测试用的 FakeNodeContext 没有它，回复节点就按普通规则渲染全文。
- 来源节点按错误策略重试时（M2.4），分接口还没交给回复节点就换一个新的，
  失败那次写的文本不会被推出去；已经交出过文本的不再重试。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

__all__ = [
    "AnswerSequencer",
    "AnswerStream",
    "StreamingAnswerContext",
    "TextTap",
]

# 把一段回复文本推出去：(回复节点 id, 文本)
PublishText = Callable[[str, str], Awaitable[None]]


class TextTap:
    """一个节点 text 输出的分接口。写入是同步的（执行器在流式回调里调），读取方异步等。

    引擎把分接口交给回复节点时调 claim()：有了读的一方，写进来的文本就算交出去了
    （错误策略据此判断还能不能重试，第 28.5 节）。
    """

    __slots__ = ("_changed", "_chunks", "_claimed", "_closed", "_ok")

    def __init__(self) -> None:
        self._chunks: list[str] = []
        self._closed = False
        self._ok = False
        self._claimed = False
        self._changed = asyncio.Event()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def ok(self) -> bool:
        """来源节点成功结束、输出已写进变量池。"""
        return self._ok

    @property
    def claimed(self) -> bool:
        """已经交给了回复节点：读的一方从头读起，之前写进来的也会被推出去。"""
        return self._claimed

    @property
    def delivered(self) -> bool:
        """往回复节点交出过文本。"""
        return self._claimed and bool(self._chunks)

    def claim(self) -> None:
        self._claimed = True

    def write(self, text: str) -> None:
        if self._closed or not text:
            return
        self._chunks.append(text)
        self._changed.set()

    def close(self, *, ok: bool) -> None:
        """来源节点结束：成功时由引擎在输出写进变量池之后调，读的一方随后渲染剩下的模板。"""
        if self._closed:
            return
        self._closed = True
        self._ok = ok
        self._changed.set()

    async def follow(self) -> AsyncIterator[str]:
        position = 0
        while True:
            if position < len(self._chunks):
                text = "".join(self._chunks[position:])
                position = len(self._chunks)
                yield text
            elif self._closed:
                return
            else:
                # 清掉再等：清和等之间没有让出事件循环，写入不会漏掉
                self._changed.clear()
                await self._changed.wait()


@dataclass(frozen=True, slots=True)
class AnswerStream:
    """提前开始的回复节点要的东西：S 之前、之后的两段模板，和 S 的分接口。"""

    source_id: str
    prefix: str
    suffix: str
    tap: TextTap


@runtime_checkable
class StreamingAnswerContext(Protocol):
    def answer_stream(self) -> AnswerStream | None:
        """这个回复节点是提前开始的时候给出 S 的分接口，否则为 None。"""
        ...


class AnswerSequencer:
    """按顺序推送多个回复节点的文本，并留下每个回复节点的全文。"""

    def __init__(self, order: Sequence[str], publish: PublishText) -> None:
        self._order = tuple(order)
        self._publish = publish
        self._head = 0
        self._done: set[str] = set()
        self._buffers: dict[str, list[str]] = {}
        self._sent: dict[str, list[str]] = {node_id: [] for node_id in self._order}
        # 推送缓冲时会让出事件循环，两个回复节点同时结束时，轮转要一个一个来
        self._turn = asyncio.Lock()

    def _is_head(self, node_id: str) -> bool:
        return self._head < len(self._order) and self._order[self._head] == node_id

    async def _send(self, node_id: str, text: str) -> None:
        self._sent.setdefault(node_id, []).append(text)
        await self._publish(node_id, text)

    async def write(self, node_id: str, text: str) -> None:
        if not text:
            return
        if node_id in self._order and not self._is_head(node_id):
            self._buffers.setdefault(node_id, []).append(text)
            return
        await self._send(node_id, text)

    async def finish(self, node_id: str) -> None:
        """回复节点结束或被跳过：轮到后面的节点，把它缓冲的文本合成一段推出去。"""
        async with self._turn:
            self._done.add(node_id)
            while self._head < len(self._order):
                current = self._order[self._head]
                buffered = self._buffers.pop(current, [])
                if buffered:
                    # 合成一段再推：分几次推的话，中途它自己新写的文本可能插到缓冲的前面
                    await self._send(current, "".join(buffered))
                if current not in self._done:
                    return
                self._head += 1

    def text_of(self, node_id: str) -> str:
        """这个回复节点推送出去的文本。"""
        return "".join(self._sent.get(node_id, ()))

    def emitted(self, node_id: str) -> str:
        """这个回复节点交出来的全部文本：推送出去的，加上还在缓冲里等着轮到它的。"""
        return self.text_of(node_id) + "".join(self._buffers.get(node_id, ()))

    def answer(self) -> str:
        """推送出去的文本按回复节点的顺序拼接（run.answer、run.end 的 answer）。"""
        return "".join(self.text_of(node_id) for node_id in self._order)

    def snapshot(self) -> tuple[dict[str, str], dict[str, str]]:
        """暂停时存下：(已推送的, 还在缓冲的)，键是回复节点 id，没有文本的不列。"""
        sent = {node_id: self.text_of(node_id) for node_id in self._sent}
        buffered = {node_id: "".join(parts) for node_id, parts in self._buffers.items()}
        return (
            {node_id: text for node_id, text in sent.items() if text},
            {node_id: text for node_id, text in buffered.items() if text},
        )

    def restore(self, sent: Mapping[str, str], buffered: Mapping[str, str]) -> None:
        """恢复时放回暂停前的文本，不推送。轮到谁由随后的 finish 按已结束的回复节点推进。"""
        for node_id, text in sent.items():
            self._sent[node_id] = [text]
        for node_id, text in buffered.items():
            self._buffers[node_id] = [text]
