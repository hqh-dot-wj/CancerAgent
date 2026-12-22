"""重建时继承手工修改（knowledge-admin-v2.md 第 4 节）。

在线改段、补段、删段留下三种记录：

- edited 段落：origin_sha 是第一次手改之前的源文件哈希；
- added 段落：手工新增，和源文件无关；
- 文档的 removed_paragraph_shas：手工删除的源文件段落的哈希。

重新分块、重新解析时，分块阶段在写新版本之前，按新解析出的段落草稿逐条处理：

1. 草稿哈希在删除记录里：跳过，保持删除；
2. 草稿哈希等于某个 edited 段落的 origin_sha：换成手改后的标题路径和正文，仍为 edited；
3. 其余照常。

全部草稿处理完后，added 段落按原来的顺序接在最后。没匹配上的 edited 段落和删除记录
算「被源文件覆盖」：手改丢掉，删除不再保持（这一段按源文件的新内容入库）。结果写进
parse_report.manual，有覆盖时加告警 manual_overridden:<n>。启停和关联问题照旧由分块阶段
按 content_sha 继承。

同一哈希出现多次（源文件里有重复段落）时按出现顺序一一对应：一条记录只消耗一份草稿。
"""

from __future__ import annotations

import uuid
from collections import Counter, deque
from collections.abc import MutableMapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.knowledge.enums import ParagraphOrigin
from app.knowledge.ingest.chunking import ParagraphDraft
from app.knowledge.ingest.report_update import merge_parse_report
from app.knowledge.tables import DocumentTable, ParagraphTable
from app.knowledge.text import paragraph_sha

__all__ = [
    "MANUAL_OVERRIDDEN_WARNING",
    "NO_MANUAL_EDITS",
    "AddedParagraph",
    "EditedParagraph",
    "ManualEdits",
    "ManualPlan",
    "PlannedParagraph",
    "load_manual_edits",
    "mark_origins",
    "plan_manual_edits",
    "save_manual_plan",
]

MANUAL_REPORT_KEY = "manual"
MANUAL_OVERRIDDEN_WARNING = "manual_overridden"


@dataclass(frozen=True, slots=True)
class EditedParagraph:
    origin_sha: str
    title_path: tuple[str, ...]
    content: str


@dataclass(frozen=True, slots=True)
class AddedParagraph:
    title_path: tuple[str, ...]
    content: str
    page_start: int | None = None
    page_end: int | None = None


@dataclass(frozen=True, slots=True)
class ManualEdits:
    """当前在线版本的手工修改；edited、added 按段落位置排序。"""

    edited: tuple[EditedParagraph, ...] = ()
    added: tuple[AddedParagraph, ...] = ()
    removed: tuple[str, ...] = ()


NO_MANUAL_EDITS = ManualEdits()


@dataclass(frozen=True, slots=True)
class PlannedParagraph:
    """新版本里的一个段落：origin_sha 只在 edited 时有值。"""

    draft: ParagraphDraft
    origin: ParagraphOrigin = ParagraphOrigin.PARSED
    origin_sha: str | None = None


@dataclass(frozen=True, slots=True)
class ManualPlan:
    """处理结果：paragraphs 是新版本的段落顺序，removed 是新版本仍保持删除的哈希。"""

    paragraphs: tuple[PlannedParagraph, ...]
    removed: tuple[str, ...] = ()
    kept_edited: int = 0
    kept_added: int = 0
    kept_removed: int = 0
    overridden: int = 0

    def report(self) -> dict[str, int]:
        return {
            "kept_edited": self.kept_edited,
            "kept_added": self.kept_added,
            "kept_removed": self.kept_removed,
            "overridden": self.overridden,
        }

    def warning(self) -> str | None:
        return f"{MANUAL_OVERRIDDEN_WARNING}:{self.overridden}" if self.overridden else None


@dataclass(slots=True)
class _Matcher:
    """还没消耗掉的删除记录和手改记录。"""

    removed: Counter[str]
    edited: dict[str, deque[EditedParagraph]] = field(default_factory=dict)
    kept_removed: list[str] = field(default_factory=list)
    kept_edited: int = 0

    @classmethod
    def of(cls, manual: ManualEdits) -> _Matcher:
        matcher = cls(removed=Counter(manual.removed))
        for item in manual.edited:
            matcher.edited.setdefault(item.origin_sha, deque()).append(item)
        return matcher

    def take(self, draft: ParagraphDraft) -> PlannedParagraph | None:
        """返回 None 表示这份草稿保持删除。"""
        sha = paragraph_sha(draft.content)
        if self.removed[sha] > 0:
            self.removed[sha] -= 1
            self.kept_removed.append(sha)
            return None
        waiting = self.edited.get(sha)
        if not waiting:
            return PlannedParagraph(draft)
        edit = waiting.popleft()
        self.kept_edited += 1
        changed = replace(draft, title_path=edit.title_path, content=edit.content)
        return PlannedParagraph(changed, ParagraphOrigin.EDITED, sha)

    def leftover(self) -> int:
        return sum(self.removed.values()) + sum(len(items) for items in self.edited.values())


def plan_manual_edits(drafts: Sequence[ParagraphDraft], manual: ManualEdits) -> ManualPlan:
    """纯计算：按第 4 节的规则把手工修改套到新解析出的段落草稿上。"""
    matcher = _Matcher.of(manual)
    planned = [item for item in (matcher.take(draft) for draft in drafts) if item is not None]
    for added in manual.added:
        draft = ParagraphDraft(
            title_path=added.title_path,
            content=added.content,
            page_start=added.page_start,
            page_end=added.page_end,
        )
        planned.append(PlannedParagraph(draft, ParagraphOrigin.ADDED))
    return ManualPlan(
        paragraphs=tuple(planned),
        removed=tuple(matcher.kept_removed),
        kept_edited=matcher.kept_edited,
        kept_added=len(manual.added),
        kept_removed=len(matcher.kept_removed),
        overridden=matcher.leftover(),
    )


def mark_origins(rows: Sequence[MutableMapping[str, Any]], plan: ManualPlan) -> None:
    """给按 plan 顺序写出的段落行补上 origin、origin_sha（行数必须和 plan 一致）。"""
    for row, item in zip(rows, plan.paragraphs, strict=True):
        row["origin"] = item.origin.value
        row["origin_sha"] = item.origin_sha


async def load_manual_edits(
    session: AsyncSession, document_id: uuid.UUID, active_version: int
) -> ManualEdits:
    """读当前在线版本的手改、手工新增和文档上的删除记录；还没有在线版本时为空。"""
    if active_version <= 0:
        return NO_MANUAL_EDITS
    para = ParagraphTable
    stmt = (
        select(
            para.origin,
            para.origin_sha,
            para.title_path,
            para.content,
            para.page_start,
            para.page_end,
        )
        .where(
            para.document_id == document_id,
            para.doc_version == active_version,
            para.origin != ParagraphOrigin.PARSED.value,
        )
        .order_by(para.position)
    )
    rows = (await session.execute(stmt)).all()
    removed_stmt = select(DocumentTable.removed_paragraph_shas).where(
        DocumentTable.id == document_id
    )
    removed = (await session.execute(removed_stmt)).scalar_one_or_none() or []
    edited = tuple(
        EditedParagraph(row.origin_sha, tuple(row.title_path or ()), row.content)
        for row in rows
        if row.origin == ParagraphOrigin.EDITED.value and row.origin_sha
    )
    added = tuple(
        AddedParagraph(tuple(row.title_path or ()), row.content, row.page_start, row.page_end)
        for row in rows
        if row.origin == ParagraphOrigin.ADDED.value
    )
    return ManualEdits(edited=edited, added=added, removed=tuple(removed))


async def save_manual_plan(session: AsyncSession, document_id: uuid.UUID, plan: ManualPlan) -> None:
    """和新版本的段落同一个事务：删除记录只留匹配上的，结果并进 parse_report.manual。"""
    await session.execute(
        update(DocumentTable)
        .where(DocumentTable.id == document_id)
        .values(removed_paragraph_shas=list(plan.removed))
        .execution_options(synchronize_session=False)
    )
    await merge_parse_report(
        session,
        document_id,
        {MANUAL_REPORT_KEY: plan.report()},
        warnings={MANUAL_OVERRIDDEN_WARNING: plan.warning()},
    )
