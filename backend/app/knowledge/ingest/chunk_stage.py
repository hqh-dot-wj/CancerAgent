"""分块阶段与术语重算（docs/design/knowledge-v1.md 第 5、6.3、6.4 节）。

分块：build_version = active_version + 1。读 blocks.json（有 FIGURE 块时再读 figures.json，
把图片描述插回原文，knowledge-figures-v1.md 第 6 节）→ 清洗 → 分段 → 分块 →
拼 tsv（带术语前缀树），在一个事务里删掉非当前版本的残留、写入新版本的段落和分块
（enabled = false）、推进到 embed 阶段。旧版本照常提供检索，直到收尾。

术语重算：术语增删后 term_version 加 1，按 id 游标分批重算落后分块的 tsv，不调模型。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, insert, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import (
    ObjectNotFoundError,
    parsed_blocks_key,
    parsed_figures_key,
    parsed_markdown_key,
)
from app.core.utils import sha256_hex, uuid7
from app.knowledge import task_names
from app.knowledge.enums import ChunkSourceType, DocumentStage, KnowledgeBaseStatus
from app.knowledge.errors import DocumentErrorCode
from app.knowledge.ingest.chunking import ParagraphDraft, build_chunks, build_paragraphs
from app.knowledge.ingest.cleaning import clean
from app.knowledge.ingest.figures.insert import describe_blocks
from app.knowledge.ingest.figures.state import FigureItem, load_figures
from app.knowledge.ingest.parsing import Block, BlockKind, load_blocks, render_markdown
from app.knowledge.ingest.stages import (
    StageClaim,
    StageFailure,
    TransientStageError,
    advance_stage,
    lock_claim,
    read_object,
    run_claimed_stage,
    send_task,
    write_object,
)
from app.knowledge.runtime import KnowledgeWorkerContext
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.tables import ChunkTable, DocumentTable, KnowledgeBaseTable, ParagraphTable
from app.knowledge.text import (
    ANALYZER_VERSION,
    TermTrie,
    build_tsvector,
    embed_text,
    paragraph_sha,
    term_trie_for,
)
from app.model_hub.catalog import estimate_text_tokens

__all__ = [
    "VersionRows",
    "VersionTarget",
    "build_version_rows",
    "retokenize_knowledge_base",
    "run_chunk_stage",
]

logger = logging.getLogger(__name__)

MARKDOWN_CONTENT_TYPE = "text/markdown; charset=utf-8"
RETOKENIZE_BATCH = 500
RETOKENIZE_BATCHES_PER_RUN = 20


@dataclass(frozen=True, slots=True)
class VersionTarget:
    """要写的版本：分块时的 term_version 一并记下，术语再变时据此补算。"""

    document_id: uuid.UUID
    kb_id: uuid.UUID
    version: int
    term_version: int


@dataclass(slots=True)
class VersionRows:
    """一个版本的段落行和分块行（列名即 ORM 属性名），position 都从 0 连续编号。"""

    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    chunks: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ParagraphCarryOver:
    """文档重建时按段落 content_sha 从旧版本继承的人工设置：启停状态与关联问题。"""

    enabled: bool = True
    questions: tuple[str, ...] = ()


class _RowBuilder:
    def __init__(
        self,
        target: VersionTarget,
        policy: ChunkPolicy,
        terms: TermTrie,
        carry_over: Mapping[str, ParagraphCarryOver] | None = None,
    ) -> None:
        self._target = target
        self._policy = policy
        self._terms = terms
        self._carry_over = carry_over or {}
        self.rows = VersionRows()

    def add(self, draft: ParagraphDraft) -> None:
        paragraph_id = uuid7()
        sha = paragraph_sha(draft.content)
        carried = self._carry_over.get(sha)
        para_enabled = carried.enabled if carried is not None else True
        self.rows.paragraphs.append(
            {
                "id": paragraph_id,
                "kb_id": self._target.kb_id,
                "document_id": self._target.document_id,
                "doc_version": self._target.version,
                "position": len(self.rows.paragraphs),
                "title_path": list(draft.title_path),
                "content": draft.content,
                "content_sha": sha,
                "page_start": draft.page_start,
                "page_end": draft.page_end,
                "token_count": estimate_text_tokens(draft.content),
                "enabled": para_enabled,
            }
        )
        for content in build_chunks(draft, self._policy):
            self.rows.chunks.append(
                self._chunk(paragraph_id, draft.title_path, content, ChunkSourceType.BODY)
            )
        if carried is not None:
            for question in carried.questions:
                self.rows.chunks.append(
                    self._chunk(paragraph_id, draft.title_path, question, ChunkSourceType.QUESTION)
                )

    def _chunk(
        self,
        paragraph_id: uuid.UUID,
        title_path: Sequence[str],
        content: str,
        source_type: ChunkSourceType = ChunkSourceType.BODY,
    ) -> dict[str, Any]:
        return {
            "id": uuid7(),
            "kb_id": self._target.kb_id,
            "document_id": self._target.document_id,
            "paragraph_id": paragraph_id,
            "doc_version": self._target.version,
            "position": len(self.rows.chunks),
            "source_type": source_type.value,
            "content": content,
            "content_sha": sha256_hex(embed_text(title_path, content)),
            "tsv": build_tsvector(title_path, content, self._terms),
            "analyzer_version": ANALYZER_VERSION,
            "term_version": self._target.term_version,
            "enabled": False,
        }


def build_version_rows(
    target: VersionTarget,
    blocks: Sequence[Block],
    policy: ChunkPolicy,
    terms: TermTrie,
    *,
    carry_over: Mapping[str, ParagraphCarryOver] | None = None,
) -> VersionRows:
    """清洗 → 分段 → 分块 → tsv 与 content_sha。纯计算，在线程里跑（jieba 分词是 CPU 活）。"""
    builder = _RowBuilder(target, policy, terms, carry_over)
    for draft in build_paragraphs(clean(blocks), policy):
        builder.add(draft)
    return builder.rows


def _policy(raw: dict[str, Any] | None) -> ChunkPolicy:
    """库里存的是 JSON：缺字段补默认值；万一不合法就用默认策略，不让文档卡住。"""
    try:
        return ChunkPolicy.model_validate(raw or {})
    except ValidationError:
        logger.warning("知识库分块策略不合法，改用默认策略", exc_info=True)
        return ChunkPolicy.model_validate({})


@dataclass(frozen=True, slots=True)
class _Inputs:
    target: VersionTarget
    policy: ChunkPolicy
    terms: TermTrie
    carry_over: dict[str, ParagraphCarryOver]


async def _load_carry_over(
    session: AsyncSession, document_id: uuid.UUID, active_version: int
) -> dict[str, ParagraphCarryOver]:
    """读取当前在线版本段落的人工启停与关联问题，供重建后按 content_sha 继承。"""
    if active_version <= 0:
        return {}
    para, chunk = ParagraphTable, ChunkTable
    p_stmt = select(para.id, para.content_sha, para.enabled).where(
        para.document_id == document_id, para.doc_version == active_version
    )
    p_rows = (await session.execute(p_stmt)).all()
    if not p_rows:
        return {}
    q_stmt = (
        select(chunk.paragraph_id, chunk.content)
        .where(
            chunk.document_id == document_id,
            chunk.doc_version == active_version,
            chunk.source_type == ChunkSourceType.QUESTION.value,
        )
        .order_by(chunk.position)
    )
    q_rows = (await session.execute(q_stmt)).all()
    questions_by_pid: dict[uuid.UUID, list[str]] = defaultdict(list)
    for pid, q_text in q_rows:
        if q_text not in questions_by_pid[pid]:
            questions_by_pid[pid].append(q_text)
    carried: dict[str, ParagraphCarryOver] = {}
    for pid, sha, enabled in p_rows:
        qs = tuple(questions_by_pid.get(pid, ()))
        if not enabled or qs:
            carried[sha] = ParagraphCarryOver(enabled=enabled, questions=qs)
    return carried


async def _load_inputs(ctx: KnowledgeWorkerContext, claim: StageClaim) -> _Inputs | None:
    doc, kb = DocumentTable, KnowledgeBaseTable
    stmt = (
        select(doc.active_version, kb.term_version, kb.chunk_policy)
        .join(kb, kb.id == doc.kb_id)
        .where(doc.id == claim.document_id)
    )
    async with ctx.session_factory() as session:
        row = (await session.execute(stmt)).one_or_none()
        if row is None:
            return None
        active_version, term_version, chunk_policy = row
        terms = await term_trie_for(session, {claim.kb_id: term_version})
        carry_over = await _load_carry_over(session, claim.document_id, active_version)
    target = VersionTarget(claim.document_id, claim.kb_id, active_version + 1, term_version)
    return _Inputs(target, _policy(chunk_policy), terms, carry_over)


async def run_chunk_stage(ctx: KnowledgeWorkerContext, document_id: uuid.UUID) -> None:
    async def work(claim: StageClaim) -> None:
        await _chunk(ctx, claim)

    await run_claimed_stage(ctx, document_id, DocumentStage.CHUNK, work)


def _decode(raw: bytes) -> tuple[Block, ...]:
    try:
        parsed, _ = load_blocks(raw)
    except ValueError as exc:
        raise StageFailure(DocumentErrorCode.PARSE_FAILED, "解析结果已损坏，请重新解析") from exc
    return parsed.blocks


async def _figure_items(ctx: KnowledgeWorkerContext, document_id: str) -> dict[str, FigureItem]:
    """figures.json 不存在或读不懂：当作一张图都没描述，FIGURE 块全部丢掉，文档照常分块。"""
    key = parsed_figures_key(document_id)
    try:
        return dict(load_figures(await ctx.storage.get_bytes(key)).items)
    except ObjectNotFoundError:
        return {}
    except ValueError:
        logger.warning("文档 %s 的 figures.json 已损坏，图片描述不入库", document_id)
        return {}
    except Exception as exc:
        logger.warning("读对象失败: %s", key, exc_info=True)
        raise TransientStageError(DocumentErrorCode.STORAGE_ERROR, "对象存储暂时不可用") from exc


async def _with_figures(
    ctx: KnowledgeWorkerContext, document_id: str, blocks: tuple[Block, ...]
) -> tuple[Block, ...]:
    """把描述插回原文，并按插回后的内容重写 content.md（给人看的版本也带上描述）。"""
    if not any(block.kind is BlockKind.FIGURE for block in blocks):
        return blocks
    described = describe_blocks(blocks, await _figure_items(ctx, document_id))
    markdown = render_markdown(described).encode("utf-8")
    key = parsed_markdown_key(document_id)
    await write_object(ctx.storage, key, markdown, content_type=MARKDOWN_CONTENT_TYPE)
    return described


async def _chunk(ctx: KnowledgeWorkerContext, claim: StageClaim) -> None:
    inputs = await _load_inputs(ctx, claim)
    if inputs is None:
        return
    document_id = str(claim.document_id)
    key = parsed_blocks_key(document_id)
    raw = await read_object(ctx.storage, key, missing="解析结果不存在，请重新解析")
    blocks = await _with_figures(ctx, document_id, _decode(raw))
    rows = await asyncio.to_thread(
        lambda: build_version_rows(
            inputs.target, blocks, inputs.policy, inputs.terms, carry_over=inputs.carry_over
        )
    )
    if not rows.chunks:
        raise StageFailure(DocumentErrorCode.EMPTY_DOCUMENT, "文档里没有可入库的文字")
    stale_terms = await _write_version(ctx, claim, inputs.target, rows)
    if stale_terms is None:
        return
    logger.info("文档 %s 分块完成：%d 个分块", claim.document_id, len(rows.chunks))
    await send_task(ctx.queue, task_names.EMBED_DOCUMENT, claim.document_id)
    if stale_terms:
        await send_task(ctx.queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, claim.kb_id)


async def _term_version_shared(session: AsyncSession, kb_id: uuid.UUID) -> int | None:
    """FOR SHARE 锁住知识库：术语变更（改 term_version）要等本事务提交，重算时就看得到新分块。"""
    stmt = (
        select(KnowledgeBaseTable.term_version)
        .where(KnowledgeBaseTable.id == kb_id)
        .with_for_update(read=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _write_version(
    ctx: KnowledgeWorkerContext, claim: StageClaim, target: VersionTarget, rows: VersionRows
) -> bool | None:
    """返回 None 表示租约已失效（已回滚）；否则返回分块期间术语是否变过（要补一次重算）。

    加锁顺序同第 7 节：先知识库（共享），再文档（排他）。
    """
    async with ctx.session_factory() as session:
        term_version = await _term_version_shared(session, claim.kb_id)
        if term_version is None or not await lock_claim(session, claim):
            return None
        # 删掉非当前版本的残留（上次中断的构建）；分块和向量随段落级联删除
        await session.execute(
            delete(ParagraphTable)
            .where(
                ParagraphTable.document_id == target.document_id,
                ParagraphTable.doc_version != target.version - 1,
            )
            .execution_options(synchronize_session=False)
        )
        await session.execute(insert(ParagraphTable), rows.paragraphs)
        await session.execute(insert(ChunkTable), rows.chunks)
        values = {"build_version": target.version}
        if not await advance_stage(session, claim, DocumentStage.EMBED, values=values):
            return None
        await session.commit()
    return term_version > target.term_version


# ---------------------------------------------------------------- 术语重算


_RETOKENIZE_SQL = """
UPDATE kb_chunk AS c
SET tsv = CAST(v.tsv AS tsvector), term_version = :term_version,
    analyzer_version = :analyzer_version
FROM unnest(CAST(:ids AS uuid[]), CAST(:tsvs AS text[])) AS v(id, tsv)
WHERE c.id = v.id
  AND (c.term_version < :term_version OR c.analyzer_version <> :analyzer_version)
"""


@dataclass(frozen=True, slots=True)
class _TermState:
    kb_id: uuid.UUID
    term_version: int
    terms: TermTrie


async def _load_term_state(ctx: KnowledgeWorkerContext, kb_id: uuid.UUID) -> _TermState | None:
    stmt = select(KnowledgeBaseTable.term_version).where(
        KnowledgeBaseTable.id == kb_id,
        KnowledgeBaseTable.status == KnowledgeBaseStatus.ACTIVE.value,
    )
    async with ctx.session_factory() as session:
        term_version = (await session.execute(stmt)).scalar_one_or_none()
        if term_version is None:
            return None
        terms = await term_trie_for(session, {kb_id: term_version})
    return _TermState(kb_id, term_version, terms)


def _tsvectors(
    rows: Sequence[tuple[uuid.UUID, str, list[str] | None]], terms: TermTrie
) -> list[str]:
    return [build_tsvector(title_path or (), content, terms) for _, content, title_path in rows]


async def _retokenize_batch(
    ctx: KnowledgeWorkerContext, state: _TermState, after: uuid.UUID | None
) -> tuple[uuid.UUID | None, bool]:
    """重算一批，返回 (游标, 是否已经做完)。term_version 只升不降：并发的新一轮不会被旧一轮覆盖。"""
    chunk = ChunkTable
    stmt = (
        select(chunk.id, chunk.content, ParagraphTable.title_path)
        .join(ParagraphTable, ParagraphTable.id == chunk.paragraph_id)
        .where(
            chunk.kb_id == state.kb_id,
            or_(
                chunk.term_version < state.term_version,
                chunk.analyzer_version != ANALYZER_VERSION,
            ),
        )
        .order_by(chunk.id)
        .limit(RETOKENIZE_BATCH)
    )
    if after is not None:
        stmt = stmt.where(chunk.id > after)
    async with ctx.session_factory() as session:
        result = await session.execute(stmt)
        rows = [(row[0], row[1], row[2]) for row in result.all()]
        if not rows:
            return after, True
        tsvs = await asyncio.to_thread(_tsvectors, rows, state.terms)
        params = {
            "ids": [row[0] for row in rows],
            "tsvs": tsvs,
            "term_version": state.term_version,
            "analyzer_version": ANALYZER_VERSION,
        }
        await session.execute(text(_RETOKENIZE_SQL), params)
        await session.commit()
    return rows[-1][0], len(rows) < RETOKENIZE_BATCH


async def retokenize_knowledge_base(
    ctx: KnowledgeWorkerContext, kb_id: uuid.UUID, *, after: uuid.UUID | None = None
) -> bool:
    """把 term_version（或分词器版本）落后的分块按批重算 tsv，返回是否已经做完。

    每次任务最多处理 RETOKENIZE_BATCHES_PER_RUN 批，做不完就带着游标重新投递自己。
    知识库不存在或正在删除时什么都不做。
    """
    state = await _load_term_state(ctx, kb_id)
    if state is None:
        return True
    cursor = after
    for _ in range(RETOKENIZE_BATCHES_PER_RUN):
        cursor, done = await _retokenize_batch(ctx, state, cursor)
        if done:
            logger.info("知识库 %s 的分块已按术语版本 %d 重算", kb_id, state.term_version)
            return True
    await send_task(ctx.queue, task_names.RETOKENIZE_KNOWLEDGE_BASE, kb_id, str(cursor))
    return False
