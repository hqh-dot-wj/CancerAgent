"""知识库接口的模型与服务里的纯函数。

名称规则、PATCH 的 null 语义、输出补默认值、游标、模糊匹配转义、阶段与任务的对应。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from http import HTTPStatus

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.core.errors import AppError
from app.core.pagination import CursorPayload, encode_cursor
from app.knowledge import task_names
from app.knowledge.bases_service import STAGE_TASKS, restart_values
from app.knowledge.enums import DocumentStage, FigureMode, ParseMode
from app.knowledge.paging import name_filter, parse_time_cursor, time_cursor
from app.knowledge.schemas.bases import (
    KnowledgeBaseCreateIn,
    KnowledgeBaseOut,
    KnowledgeBaseUpdateIn,
)
from app.knowledge.schemas.common import ChunkPolicy
from app.knowledge.tables import KnowledgeBaseTable

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 21, 8, 30, tzinfo=UTC)


def test_create_in_defaults_and_normalization() -> None:
    data = KnowledgeBaseCreateIn.model_validate(
        {"name": "  Cafe\u0301 手册 ", "space_id": 1, "description": "   "}
    )
    assert data.name == "Café 手册"  # NFC 合成、去首尾空白
    assert data.description is None
    assert data.parse_mode is ParseMode.AUTO
    assert data.allow_external_parse is None  # 不传时由服务取配置
    assert data.chunk_policy == ChunkPolicy.model_validate({})
    assert data.retrieval_defaults.top_n == 5
    assert (data.figure_mode, data.figure_model_or_route) == (FigureMode.OFF, None)
    assert data.figure_max_per_document == 50
    multiline = KnowledgeBaseCreateIn(name="库", space_id=1, description="第一行\r\n第二行")
    assert multiline.description == "第一行\n第二行"


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "手册\u200b", "space_id": 1},  # 零宽字符
        {"name": "", "space_id": 1},
        {"name": "库", "space_id": 0},
        {"name": "库", "space_id": 2**31},
        {"name": "库", "space_id": 1, "ocr_model_or_route": "@ocr route"},
        {"name": "库", "space_id": 1, "parse_mode": "cloud"},
        {"name": "库", "space_id": 1, "figure_mode": "ocr"},
        {"name": "库", "space_id": 1, "figure_max_per_document": 0},
        {"name": "库", "space_id": 1, "figure_max_per_document": 501},
        {"name": "库", "space_id": 1, "figure_model_or_route": "qwen vl"},
        {
            "name": "库",
            "space_id": 1,
            "chunk_policy": {"chunk_min_chars": 500, "chunk_max_chars": 400},
        },
    ],
)
def test_create_in_rejects_bad_input(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        KnowledgeBaseCreateIn.model_validate(payload)


def test_update_in_null_semantics_and_column_values() -> None:
    with pytest.raises(ValidationError, match="name"):
        KnowledgeBaseUpdateIn.model_validate({"name": None})
    with pytest.raises(ValidationError, match="chunk_policy"):
        KnowledgeBaseUpdateIn.model_validate({"chunk_policy": None})
    cleared = KnowledgeBaseUpdateIn.model_validate(
        {"description": None, "ocr_model_or_route": None}
    )
    assert cleared.column_values() == {"description": None, "ocr_model_or_route": None}
    data = KnowledgeBaseUpdateIn.model_validate(
        {"parse_mode": "ocr", "chunk_policy": {"chunk_max_chars": 800}, "description": ""}
    )
    values = data.column_values()
    assert values["parse_mode"] == "ocr" and type(values["parse_mode"]) is str
    assert values["chunk_policy"]["chunk_max_chars"] == 800
    assert values["chunk_policy"]["overlap_sentences"] == 1  # 策略整体替换，未给的字段取默认值
    assert values["description"] is None
    assert KnowledgeBaseUpdateIn.model_validate({}).column_values() == {}
    figure = KnowledgeBaseUpdateIn.model_validate(
        {"figure_mode": "describe", "figure_model_or_route": None, "figure_max_per_document": 8}
    )
    assert figure.column_values() == {
        "figure_mode": "describe",
        "figure_model_or_route": None,
        "figure_max_per_document": 8,
    }
    for field in ("figure_mode", "figure_max_per_document"):
        with pytest.raises(ValidationError, match=field):
            KnowledgeBaseUpdateIn.model_validate({field: None})


def test_out_from_row_fills_policy_defaults_and_sorts_actions() -> None:
    kb_id = uuid.uuid4()
    row = KnowledgeBaseTable(
        id=kb_id,
        name="手册",
        description=None,
        owner_id="u_1",
        status="active",
        space_id=1,
        pending_space_id=2,
        previous_space_id=None,
        parse_mode="local",
        allow_external_parse=False,
        ocr_model_or_route=None,
        rerank_model_or_route="@rerank",
        figure_mode="describe",
        figure_model_or_route="@vision",
        figure_max_per_document=20,
        chunk_policy={"chunk_max_chars": 900},
        retrieval_defaults={},
        access_controlled=True,
        document_count=3,
        chunk_count=40,
        created_at=NOW,
        updated_at=NOW,
    )
    out = KnowledgeBaseOut.from_row(row, {"view", "edit", "delete"})
    assert out.id == str(kb_id)
    assert out.parse_mode is ParseMode.LOCAL
    assert (out.figure_mode, out.figure_model_or_route) == (FigureMode.DESCRIBE, "@vision")
    assert out.figure_max_per_document == 20
    assert out.chunk_policy.chunk_max_chars == 900
    assert out.chunk_policy.paragraph_max_chars == 1500
    assert out.retrieval_defaults.rrf_k == 60
    assert out.my_actions == ["delete", "edit", "view"]
    assert out.model_dump(mode="json")["created_at"] == "2026-12-21T08:30:00Z"


def test_time_cursor_roundtrip_and_invalid_values() -> None:
    row_id = uuid.uuid4()
    assert parse_time_cursor(time_cursor(NOW, row_id)) == (NOW, row_id)
    naive = encode_cursor(CursorPayload(sort_value="2026-12-21T08:30:00", id=str(row_id)))
    assert parse_time_cursor(naive) == (NOW, row_id)  # 不带时区的按 UTC
    for bad in (
        "not-a-cursor!",
        encode_cursor(CursorPayload(sort_value="yesterday", id=str(row_id))),
        encode_cursor(CursorPayload(sort_value=NOW.isoformat(), id="kb_1")),
    ):
        with pytest.raises(AppError) as caught:
            parse_time_cursor(bad)
        assert (caught.value.status_code, caught.value.code) == (
            HTTPStatus.BAD_REQUEST,
            "INVALID_CURSOR",
        )


def test_name_filter_matches_literally() -> None:
    assert name_filter(KnowledgeBaseTable.name, None) is None
    assert name_filter(KnowledgeBaseTable.name, "   ") is None
    condition = name_filter(KnowledgeBaseTable.name, " 50%_a\\b ")
    assert condition is not None
    compiled = condition.compile(dialect=postgresql.dialect())
    assert list(compiled.params.values()) == ["%50\\%\\_a\\\\b%"]
    assert "ILIKE" in str(compiled)


def test_every_stage_has_a_task_and_restart_clears_lease() -> None:
    assert set(STAGE_TASKS) == set(DocumentStage)
    assert STAGE_TASKS[DocumentStage.OCR] == task_names.OCR_SUBMIT_DOCUMENT
    assert STAGE_TASKS[DocumentStage.EMBED] == task_names.EMBED_DOCUMENT
    values = restart_values(DocumentStage.CHUNK)
    assert values["status"] == "processing" and values["stage"] == "chunk"
    assert values["attempts"] == 0
    assert values["lease_token"] is None and values["lease_until"] is None
    assert values["error_code"] is None and values["error_detail"] is None
