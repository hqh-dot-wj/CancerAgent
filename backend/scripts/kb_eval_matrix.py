"""基线评测矩阵 cli.py kb-eval-matrix（docs/design/knowledge-admin-v2.md 第 6 节）。

按固定组合各跑一次知识库评测，打印 Recall@5、MRR、向量路 Recall@5 的对比表：
默认参数、关重排、邻段窗口 1、开改写（用库上的改写模型，库上没配时跳过这一组）。

评测复用 retrieval.evaluate（评测作业、换模型校验用的同一个），只读：不建评测作业，也不改
last_eval。计量用途记 eval_run、带上库，不记用户。会调用外部模型（向量、重排、改写），产生费用：
执行前打印要跑的组合，等确认；--yes 跳过确认。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.crypto import EnvelopeCipher
from app.core.database import DatabaseManager
from app.core.http_client import HttpClientPool
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.core.worker_runtime import WorkerResources
from app.knowledge.enums import KnowledgeBaseStatus
from app.knowledge.retrieval import (
    EvalReport,
    RetrievalService,
    evaluate,
    knowledge_attribution,
    load_eval_cases,
)
from app.knowledge.runtime import KnowledgeWorkerContext, context_from_resources
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.tables import KnowledgeBaseTable
from app.model_hub.domain import UsagePurpose
from scripts.text_table import markdown_table

__all__ = [
    "EVAL_MATRIX_COMMAND",
    "EvalCombo",
    "MatrixRow",
    "MatrixTarget",
    "add_eval_matrix_command",
    "build_combos",
    "confirm",
    "format_plan",
    "format_table",
    "run_eval_matrix",
    "run_matrix",
]

EVAL_MATRIX_COMMAND = "kb-eval-matrix"
QUERY_MODEL_KEY = "query_model_or_route"  # 迁移 0009 之前改写模型记在 retrieval_defaults 里
SCORE_DIGITS = 4
_YES = frozenset({"y", "yes"})
_HEADERS = ("组合", "Recall@5", "MRR", "向量路 Recall@5", "有效用例", "降级用例")

type ComboEvaluator = Callable[[EvalCombo], Awaitable[EvalReport]]


@dataclass(frozen=True, slots=True)
class EvalCombo:
    key: str
    label: str
    options: RetrievalOptions | None  # None：库上的默认参数


@dataclass(frozen=True, slots=True)
class MatrixTarget:
    kb_id: uuid.UUID
    name: str
    case_count: int
    rerank_model: str | None
    rewrite_model: str | None


@dataclass(frozen=True, slots=True)
class MatrixRow:
    """一组的结果；这一组出错时 report 为空，error 是异常类型名。"""

    combo: EvalCombo
    report: EvalReport | None
    error: str | None = None


def build_combos(rewrite_model: str | None) -> tuple[list[EvalCombo], list[str]]:
    """固定组合，第一组是默认参数（对比的基准）。返回（组合，跳过的组合及原因）。"""
    options = RetrievalOptions.model_validate
    combos = [
        EvalCombo("default", "默认参数", None),
        EvalCombo("no_rerank", "关重排", options({"rerank": False})),
        EvalCombo("neighbor_1", "邻段窗口 1", options({"neighbor_window": 1})),
    ]
    if not rewrite_model:
        return combos, ["开改写：库上没有改写模型"]
    rewrite = options({"rewrite_query": True, "query_model_or_route": rewrite_model})
    return [*combos, EvalCombo("rewrite", f"开改写（{rewrite_model}）", rewrite)], []


def format_plan(target: MatrixTarget, combos: Sequence[EvalCombo], skipped: Sequence[str]) -> str:
    lines = [
        f"知识库：{target.name}（{target.kb_id}）",
        f"评测用例：{target.case_count} 条；重排模型：{target.rerank_model or '未配置'}",
        f"将跑 {len(combos)} 组评测：",
        *(f"  {index}. {combo.label}" for index, combo in enumerate(combos, start=1)),
        *(f"  跳过 {reason}" for reason in skipped),
        f"每组按用例数调用向量、重排、改写模型，共约 {len(combos) * target.case_count} 次检索，"
        "产生费用。",
    ]
    return "\n".join(lines)


def confirm(reader: Callable[[str], str] = input) -> bool:
    """输入 y 才继续；没有终端（读到文件尾）时当作不同意。"""
    try:
        answer = reader("确认执行？输入 y 继续：")
    except EOFError:
        return False
    return answer.strip().lower() in _YES


def _score(value: float, base: float | None) -> str:
    text = f"{value:.{SCORE_DIGITS}f}"
    if base is None:
        return text
    return f"{text}（{value - base:+.{SCORE_DIGITS}f}）"


def _cells(report: EvalReport, base: EvalReport | None) -> list[str]:
    degraded = sum(1 for case in report.per_case if case.errors)
    return [
        _score(report.recall_at_5, base.recall_at_5 if base else None),
        _score(report.mrr, base.mrr if base else None),
        _score(report.vector_recall_at_5, base.vector_recall_at_5 if base else None),
        f"{report.evaluated_count}/{report.case_count}",
        str(degraded),
    ]


def format_table(rows: Sequence[MatrixRow]) -> str:
    """括号里是和第一组（默认参数）的差；某一组失败时这一行只写原因。"""
    base = rows[0].report if rows else None
    body: list[list[str]] = []
    for index, row in enumerate(rows):
        if row.report is None:
            body.append([row.combo.label, f"失败：{row.error}"])
            continue
        body.append([row.combo.label, *_cells(row.report, base if index else None)])
    return markdown_table(_HEADERS, body)


async def run_matrix(combos: Sequence[EvalCombo], evaluate_one: ComboEvaluator) -> list[MatrixRow]:
    """按顺序一组一组跑；某一组出错不影响其他组。"""
    rows: list[MatrixRow] = []
    for combo in combos:
        try:
            report = await evaluate_one(combo)
        except Exception as exc:  # 评测里什么异常都可能有：记下这一组，接着跑下一组
            rows.append(MatrixRow(combo, None, type(exc).__name__))
            continue
        rows.append(MatrixRow(combo, report))
    return rows


# ---------------------------------------------------------------- 连库与执行


async def load_target(session: AsyncSession, kb_id: uuid.UUID) -> MatrixTarget | None:
    """在服务的库才评；不存在或正在删除时为 None。"""
    kb = KnowledgeBaseTable
    stmt = select(
        kb.name, kb.status, kb.rerank_model_or_route, kb.query_model_or_route, kb.retrieval_defaults
    ).where(kb.id == kb_id)
    row = (await session.execute(stmt)).one_or_none()
    if row is None or row.status != KnowledgeBaseStatus.ACTIVE.value:
        return None
    legacy = (row.retrieval_defaults or {}).get(QUERY_MODEL_KEY)
    rewrite = row.query_model_or_route or (legacy if isinstance(legacy, str) else None)
    cases = await load_eval_cases(session, kb_id)
    return MatrixTarget(kb_id, row.name, len(cases), row.rerank_model_or_route, rewrite)


@asynccontextmanager
async def _worker_context(settings: Settings) -> AsyncIterator[KnowledgeWorkerContext]:
    """和 worker 一样的上下文（模型中心门面、对象存储），用完关掉连接。"""
    resources = WorkerResources(
        settings=settings,
        db=DatabaseManager(settings),
        redis=RedisManager(settings),
        storage=S3StorageClient(settings),
        cipher=EnvelopeCipher(
            active_version=settings.encryption_master_key_version,
            key_ring=settings.master_key_ring(),
        ),
        http_client_pool=HttpClientPool(),
    )
    try:
        yield context_from_resources(resources)
    finally:
        await resources.aclose()


def combo_evaluator(ctx: KnowledgeWorkerContext, target: MatrixTarget) -> ComboEvaluator:
    """同 eval_runs.evaluate_with_retrieval，只是不记用户。"""
    attribution = knowledge_attribution(None, kb_id=target.kb_id, purpose=UsagePurpose.EVAL_RUN)

    async def evaluate_one(combo: EvalCombo) -> EvalReport:
        async with ctx.session_factory() as session:
            cases = await load_eval_cases(session, target.kb_id)
            service = RetrievalService(session, ctx.model_hub(session), ctx.settings)
            return await evaluate(
                service,
                kb_id=target.kb_id,
                cases=cases,
                options=combo.options,
                attribution=attribution,
            )

    return evaluate_one


async def _load(settings: Settings, kb_id: uuid.UUID) -> MatrixTarget | None:
    db = DatabaseManager(settings)
    try:
        async with db.session_factory() as session:
            return await load_target(session, kb_id)
    finally:
        await db.dispose()


async def _execute(
    settings: Settings, target: MatrixTarget, combos: Sequence[EvalCombo]
) -> list[MatrixRow]:
    async with _worker_context(settings) as ctx:
        return await run_matrix(combos, combo_evaluator(ctx, target))


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    """psycopg 异步模式不支持 Windows 默认的 Proactor 事件循环。"""
    return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)


def _prepare(raw_id: str) -> tuple[Settings, MatrixTarget] | str:
    """连库读出要评的库；不能评时返回原因。"""
    try:
        kb_id = uuid.UUID(raw_id)
    except ValueError:
        return f"知识库 id 不对：{raw_id}"
    try:
        settings = get_settings()
    except ValidationError as exc:
        return f"环境配置不完整：{exc}"
    target = _run(_load(settings, kb_id))
    if target is None:
        return "找不到这个知识库，或它正在删除"
    if target.case_count == 0:
        return "这个知识库还没有评测用例"
    return settings, target


def run_eval_matrix(
    raw_id: str, *, assume_yes: bool = False, reader: Callable[[str], str] = input
) -> int:
    prepared = _prepare(raw_id)
    if isinstance(prepared, str):
        print(prepared, file=sys.stderr)
        return 1
    settings, target = prepared
    combos, skipped = build_combos(target.rewrite_model)
    print(format_plan(target, combos, skipped))
    if not assume_yes and not confirm(reader):
        print("已取消，没有调用任何模型")
        return 1
    print(format_table(_run(_execute(settings, target, combos))))
    return 0


def add_eval_matrix_command(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = sub.add_parser(
        EVAL_MATRIX_COMMAND, help="按固定组合各跑一次知识库评测，打印对比表（会调用模型、产生费用）"
    )
    parser.add_argument("--kb", required=True, help="知识库 id")
    parser.add_argument("--yes", action="store_true", help="不再询问，直接执行")
