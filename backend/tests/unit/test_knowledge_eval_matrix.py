"""cli.py kb-eval-matrix：组合的构造、确认、表格输出；不连库，也不调模型。"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import pytest

import cli
from app.core.config import Settings
from app.knowledge.retrieval import CaseResult, EvalReport
from app.knowledge.runtime import KnowledgeWorkerContext
from app.model_hub.domain import UsagePurpose
from scripts import kb_eval_matrix as matrix
from scripts.kb_eval_matrix import (
    EvalCombo,
    MatrixRow,
    MatrixTarget,
    build_combos,
    confirm,
    format_plan,
    format_table,
    run_eval_matrix,
    run_matrix,
)
from scripts.text_table import display_width
from tests.helpers.knowledge_fakes import FakeModelHub, FakeObjectStorage, RecordingTaskQueue

pytestmark = pytest.mark.unit

KB_ID = uuid.UUID("01890000-0000-7000-8000-000000000001")
TARGET = MatrixTarget(KB_ID, "产品手册", 10, "bge-reranker", "qwen3.8-flash")


def _report(recall: float, mrr: float, vector: float, *, degraded: int = 0) -> EvalReport:
    cases = tuple(
        CaseResult(uuid.uuid4(), recall, mrr, vector, 1, (), errors=("rerank",) * (i < degraded))
        for i in range(8)
    )
    return EvalReport(1, 10, 8, recall, mrr, vector, (), cases)


def _set(options: Any) -> dict[str, Any]:
    return options.model_dump(exclude_defaults=True)


def _cells_of(line: str) -> list[str]:
    return [cell.strip() for cell in line.split("|")[1:-1]]


def test_combos_with_rewrite_model() -> None:
    combos, skipped = build_combos("qwen3.8-flash")
    assert [combo.key for combo in combos] == ["default", "no_rerank", "neighbor_1", "rewrite"]
    assert combos[0].options is None
    assert _set(combos[1].options) == {"rerank": False}
    assert _set(combos[2].options) == {"neighbor_window": 1}
    assert _set(combos[3].options) == {
        "rewrite_query": True,
        "query_model_or_route": "qwen3.8-flash",
    }
    assert combos[3].label == "开改写（qwen3.8-flash）"
    assert skipped == []


@pytest.mark.parametrize("model", [None, ""])
def test_rewrite_is_skipped_without_kb_model(model: str | None) -> None:
    combos, skipped = build_combos(model)
    assert [combo.key for combo in combos] == ["default", "no_rerank", "neighbor_1"]
    assert skipped == ["开改写：库上没有改写模型"]


def test_plan_lists_combos_and_cost() -> None:
    combos, skipped = build_combos(None)
    plan = format_plan(TARGET, combos, skipped)
    assert f"知识库：产品手册（{KB_ID}）" in plan
    assert "评测用例：10 条；重排模型：bge-reranker" in plan
    assert "  1. 默认参数\n  2. 关重排\n  3. 邻段窗口 1\n  跳过 开改写：库上没有改写模型" in plan
    assert "共约 30 次检索" in plan
    assert "产生费用" in plan


def test_table_shows_differences_from_default() -> None:
    combos, _ = build_combos("qwen3.8-flash")
    rows = [
        MatrixRow(combos[0], _report(0.8, 0.65, 0.7)),
        MatrixRow(combos[1], _report(0.75, 0.6, 0.7)),
        MatrixRow(combos[2], _report(0.85, 0.7, 0.7, degraded=2)),
        MatrixRow(combos[3], None, "TimeoutError"),
    ]
    lines = format_table(rows).splitlines()
    assert _cells_of(lines[0]) == [
        "组合",
        "Recall@5",
        "MRR",
        "向量路 Recall@5",
        "有效用例",
        "降级用例",
    ]
    assert len({display_width(line) for line in lines}) == 1  # 按显示宽度对齐
    cells = [_cells_of(line) for line in lines[2:]]
    assert cells[0] == ["默认参数", "0.8000", "0.6500", "0.7000", "8/10", "0"]
    assert cells[1] == [
        "关重排",
        "0.7500（-0.0500）",
        "0.6000（-0.0500）",
        "0.7000（+0.0000）",
        "8/10",
        "0",
    ]
    assert cells[2][1] == "0.8500（+0.0500）"
    assert cells[2][-1] == "2"
    assert cells[3][:2] == ["开改写（qwen3.8-flash）", "失败：TimeoutError"]


def test_table_without_baseline() -> None:
    combos, _ = build_combos(None)
    rows = [
        MatrixRow(combos[0], None, "RuntimeError"),
        MatrixRow(combos[1], _report(0.5, 0.5, 0.5)),
    ]
    lines = format_table(rows).splitlines()
    assert _cells_of(lines[2])[:2] == ["默认参数", "失败：RuntimeError"]
    assert _cells_of(lines[3])[:2] == ["关重排", "0.5000"]  # 基准失败时不算差


async def test_run_matrix_keeps_going_after_a_failure() -> None:
    combos, _ = build_combos("qwen3.8-flash")
    seen: list[str] = []

    async def evaluate_one(combo: EvalCombo) -> EvalReport:
        seen.append(combo.key)
        if combo.key == "no_rerank":
            raise TimeoutError
        return _report(0.8, 0.6, 0.7)

    rows = await run_matrix(combos, evaluate_one)
    assert seen == ["default", "no_rerank", "neighbor_1", "rewrite"]
    assert [row.error for row in rows] == [None, "TimeoutError", None, None]
    assert rows[1].report is None


@pytest.mark.parametrize(
    ("answer", "agreed"), [("y", True), (" YES ", True), ("n", False), ("", False)]
)
def test_confirm(answer: str, agreed: bool) -> None:
    prompts: list[str] = []

    def reader(prompt: str) -> str:
        prompts.append(prompt)
        return answer

    assert confirm(reader) is agreed
    assert prompts == ["确认执行？输入 y 继续："]


def test_confirm_without_terminal_is_no() -> None:
    def reader(_: str) -> str:
        raise EOFError

    assert confirm(reader) is False


@pytest.fixture
def executed(monkeypatch: pytest.MonkeyPatch, test_settings: Settings) -> list[Sequence[EvalCombo]]:
    """连库读库换成替身；_execute 只记下要跑的组合，不调模型。"""
    calls: list[Sequence[EvalCombo]] = []

    async def execute(
        settings: Settings, target: MatrixTarget, combos: Sequence[EvalCombo]
    ) -> list[MatrixRow]:
        assert settings is test_settings
        assert target is TARGET
        calls.append(combos)
        return [MatrixRow(combo, _report(0.8, 0.6, 0.7)) for combo in combos]

    monkeypatch.setattr(matrix, "_prepare", lambda raw: (test_settings, TARGET))
    monkeypatch.setattr(matrix, "_execute", execute)
    return calls


def test_declined_runs_nothing(
    executed: list[Sequence[EvalCombo]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_eval_matrix(str(KB_ID), reader=lambda _: "n") == 1
    out = capsys.readouterr().out
    assert "将跑 4 组评测" in out
    assert "已取消，没有调用任何模型" in out
    assert executed == []


def test_confirmed_runs_every_combo(
    executed: list[Sequence[EvalCombo]], capsys: pytest.CaptureFixture[str]
) -> None:
    assert run_eval_matrix(str(KB_ID), reader=lambda _: "y") == 0
    [combos] = executed
    assert [combo.key for combo in combos] == ["default", "no_rerank", "neighbor_1", "rewrite"]
    assert "| 默认参数" in capsys.readouterr().out


def test_yes_skips_the_question(executed: list[Sequence[EvalCombo]]) -> None:
    def reader(_: str) -> str:
        raise AssertionError("--yes 不该再问")

    assert run_eval_matrix(str(KB_ID), assume_yes=True, reader=reader) == 0
    assert len(executed) == 1


def test_bad_kb_id_stops_before_connecting(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_eval_matrix("not-a-uuid", reader=lambda _: "y") == 1
    assert "知识库 id 不对：not-a-uuid" in capsys.readouterr().err


def test_cli_dispatches_with_yes_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, bool]] = []

    def fake(raw_id: str, *, assume_yes: bool = False) -> int:
        calls.append((raw_id, assume_yes))
        return 0

    monkeypatch.setattr(cli, "run_eval_matrix", fake)
    assert cli.main(["kb-eval-matrix", "--kb", str(KB_ID)]) == 0
    assert cli.main(["kb-eval-matrix", "--kb", str(KB_ID), "--yes"]) == 0
    assert calls == [(str(KB_ID), False), (str(KB_ID), True)]


async def test_evaluator_uses_kb_attribution_and_combo_options(
    monkeypatch: pytest.MonkeyPatch, test_settings: Settings
) -> None:
    """每组在自己的会话上建检索服务；用途 eval_run、带上库、不记用户；参数原样传给评测。"""
    hub = FakeModelHub()
    sessions: list[object] = []
    seen: list[dict[str, Any]] = []

    @asynccontextmanager
    async def session_factory() -> AsyncIterator[object]:
        session = object()
        sessions.append(session)
        yield session

    async def load_cases(session: object, kb_id: uuid.UUID) -> list[object]:
        assert session is sessions[-1]
        assert kb_id == KB_ID
        return []

    async def evaluate(service: Any, **kwargs: Any) -> EvalReport:
        assert service.session is sessions[-1]
        seen.append(kwargs)
        return _report(0.8, 0.6, 0.7)

    def hub_for(session: object) -> FakeModelHub:
        assert session is sessions[-1]
        return hub

    monkeypatch.setattr(matrix, "load_eval_cases", load_cases)
    monkeypatch.setattr(matrix, "evaluate", evaluate)
    factory: Any = session_factory  # 替身会话：只认身份，不连库
    ctx = KnowledgeWorkerContext(
        settings=test_settings,
        session_factory=factory,
        storage=FakeObjectStorage(),
        queue=RecordingTaskQueue(),
        model_hub_factory=hub_for,
    )
    combos, _ = build_combos("qwen3.8-flash")
    rows = await run_matrix(combos[:2], matrix.combo_evaluator(ctx, TARGET))

    assert [row.error for row in rows] == [None, None]
    assert len(sessions) == 2
    assert [call["options"] for call in seen] == [None, combos[1].options]
    for call in seen:
        assert call["kb_id"] == KB_ID
        assert call["cases"] == []
        attribution = call["attribution"]
        assert attribution.purpose is UsagePurpose.EVAL_RUN
        assert attribution.kb_id == str(KB_ID)
        assert attribution.user_id is None
    assert hub.attributions == []  # 评测换成了替身，模型一次都没调
