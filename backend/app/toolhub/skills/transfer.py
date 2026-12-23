"""技能节点的输入文件写进工作区、产出文件取出来（docs/design/store-v1.md 10.5、11.3）。

- 写进：先把文件全部读出来，核对大小和 sha256，再独占会话写进 inputs/，存成一份新的快照：要么全部
  写进去，要么一个都没有。重名的加序号，按传入的顺序；
- 取出：从最新的一份快照里取 outputs/ 下的文件，按路径排，最多 20 个，一个文件写成一个对象。有一个
  没写成，或者写到一半被取消，已经写的都删掉。文件名是脚本起的，要显示出来、交给下游的模型，先脱敏；
  最后一段只有空白的，下载时没有名字可用，换成兜底名。内容不动。
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import posixpath
from collections.abc import Container, Sequence
from dataclasses import dataclass, field

from app.core.storage import UNNAMED_FILE, filename_or_unnamed, run_file_key
from app.core.utils import gather_bounded, new_prefixed_id
from app.toolhub.executor.redact import Redactor
from app.toolhub.service import SkillInputFile, SkillOutputFile, ToolCallContext
from app.toolhub.skills.errors import SkillArgumentsError, SkillError, WorkspaceUnavailableError
from app.toolhub.skills.media_types import media_type
from app.toolhub.skills.objects import SkillObjects
from app.toolhub.skills.paths import INPUTS_PREFIX, OUTPUTS_PREFIX, write_problem
from app.toolhub.skills.sessions import SkillSessions
from app.toolhub.skills.snapshot import (
    Snapshot,
    Workspace,
    check_usage,
    read_files,
    unpack,
)

__all__ = ["OUTPUT_FILES_MAX", "SkillTransfer", "add_inputs"]

OUTPUT_FILES_MAX = 20
FILE_ID_PREFIX = "rf"
NAME_MAX_CHARS = 512  # 产出文件的名字按这么长存；更长的只留文件名，一段最多 255 字节
_CONCURRENCY = 4
_FIRST_NUMBER = 2


# ---------------------------------------------------------------- 写进 inputs/


def _checked(path: str) -> str:
    problem = write_problem(path)
    if problem is not None:
        raise SkillArgumentsError(f"输入文件的路径 {path!r} 不合规：{problem}")
    return path


def _intact(data: bytes, file: SkillInputFile) -> bool:
    return len(data) == file.size and hashlib.sha256(data).hexdigest() == file.sha256


def _free(path: str, taken: Container[str]) -> str:
    """被占用的加序号：a.txt → a-2.txt。"""
    if path not in taken:
        return path
    stem, suffix = posixpath.splitext(path)
    numbered = (f"{stem}-{number}{suffix}" for number in itertools.count(_FIRST_NUMBER))
    return next(candidate for candidate in numbered if candidate not in taken)


def _free_path(workspace: Workspace, path: str) -> str:
    """不和工作区里已有的重名。上级目录的名字已经是文件的，目录加序号。"""
    *parents, name = path.split("/")
    prefix = ""
    for parent in parents:
        prefix = _free(prefix + parent, workspace.files) + "/"
    return _free(prefix + name, workspace.files.keys() | workspace.dirs)


def add_inputs(
    data: bytes, files: Sequence[SkillInputFile], contents: Sequence[bytes]
) -> tuple[Snapshot, tuple[str, ...]]:
    """（写进以后的快照，每个文件的路径）。"""
    workspace = unpack(data)
    paths: list[str] = []
    for file, content in zip(files, contents, strict=True):
        path = _checked(_free_path(workspace, INPUTS_PREFIX + file.name))
        workspace.write(path, content)
        paths.append(path)
    return workspace.snapshot(), tuple(paths)


# ---------------------------------------------------------------- 取出 outputs/


@dataclass(frozen=True, slots=True)
class _Output:
    """要写成对象的一个文件。"""

    id: str
    key: str
    name: str
    content: bytes = field(repr=False)


def _shown_name(path: str, redactor: Redactor) -> str:
    name = redactor.text(path.removeprefix(OUTPUTS_PREFIX))
    if filename_or_unnamed(name) == UNNAMED_FILE:
        name = posixpath.join(posixpath.dirname(name), UNNAMED_FILE)
    return name if len(name) <= NAME_MAX_CHARS else posixpath.basename(name)


def _output(run_id: str, name: str, content: bytes) -> _Output:
    file_id = new_prefixed_id(FILE_ID_PREFIX)
    return _Output(file_id, run_file_key(run_id, file_id), name, content)


def _is_output(path: str) -> bool:
    return path.startswith(OUTPUTS_PREFIX)


# ---------------------------------------------------------------- 读写


def _all_or_raise[T](results: Sequence[T | SkillError]) -> list[T]:
    done: list[T] = []
    for result in results:
        if isinstance(result, SkillError):
            raise result
        done.append(result)
    return done


class SkillTransfer:
    def __init__(self, sessions: SkillSessions, objects: SkillObjects) -> None:
        self._sessions = sessions
        self._objects = objects

    async def bring_in(
        self, files: Sequence[SkillInputFile], ctx: ToolCallContext
    ) -> tuple[str, ...]:
        """返回和 files 一一对应的工作区路径。"""
        if not files:
            return ()
        self._sessions.require_ready()
        for file in files:
            _checked(INPUTS_PREFIX + file.name)
        check_usage([file.size for file in files])  # 放不下的不用读出来
        async with self._sessions.within_deadline(ctx):
            results = await gather_bounded(files, self._fetched, concurrency=_CONCURRENCY)
            contents = _all_or_raise(results)
        async with self._sessions.exclusive(ctx), self._sessions.within_deadline(ctx):
            stored = await self._sessions.latest(ctx)
            data = await self._sessions.read(stored)
            snapshot, paths = await asyncio.to_thread(add_inputs, data, files, contents)
            await self._sessions.save(ctx, stored, snapshot)
        return paths

    async def _fetched(self, file: SkillInputFile) -> bytes | SkillError:
        """错误放在返回值里：gather_bounded 遇到异常就抛，不等别的读完。"""
        try:
            data = await self._objects.read(file.object_key)
        except SkillError as exc:
            return exc
        if not await asyncio.to_thread(_intact, data, file):
            return WorkspaceUnavailableError("输入文件的内容和记录的不符")
        return data

    async def take_out(
        self, ctx: ToolCallContext, redactor: Redactor
    ) -> tuple[tuple[SkillOutputFile, ...], int]:
        """（写成对象的文件，超过个数上限没有取的）；没有工作区、没有产出时是空的。"""
        self._sessions.require_ready()
        async with self._sessions.within_deadline(ctx):
            data = await self._sessions.read(await self._sessions.latest(ctx))
            found = await asyncio.to_thread(read_files, data, _is_output)
        picked = sorted(found)[:OUTPUT_FILES_MAX]
        outputs = [_output(ctx.run_id, _shown_name(path, redactor), found[path]) for path in picked]
        try:
            async with self._sessions.within_deadline(ctx):
                results = await gather_bounded(outputs, self._written, concurrency=_CONCURRENCY)
            return tuple(_all_or_raise(results)), len(found) - len(picked)
        except (SkillError, asyncio.CancelledError):
            await self._objects.discard([output.key for output in outputs])
            raise

    async def _written(self, output: _Output) -> SkillOutputFile | SkillError:
        kind = media_type(output.name)
        try:
            stored = await self._objects.write(output.key, output.content, media_type=kind)
        except SkillError as exc:
            return exc
        return SkillOutputFile(
            id=output.id,
            name=output.name,
            mime_type=kind,
            size=stored.size_bytes,
            sha256=stored.sha256,
            object_key=output.key,
        )
