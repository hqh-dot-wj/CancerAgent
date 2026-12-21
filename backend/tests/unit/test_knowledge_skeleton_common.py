"""骨架：策略模型、写集合、向量布局与字面量、文档解析作业句柄。"""

from __future__ import annotations

import math
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app.knowledge.schemas.common import ChunkPolicy, RetrievalDefaults, RetrievalOptions
from app.knowledge.spaces.write_set import compute_write_set
from app.knowledge.vectors import SpaceLayout, partition_name, query_cast, vector_expr
from app.knowledge.vectors.literals import vector_literal
from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    DataResidency,
    DocumentParseJobHandle,
    ProtocolKind,
)
from app.model_hub.schemas import EmbeddingSpaceCreateIn

pytestmark = pytest.mark.unit


def test_chunk_policy_defaults_and_order() -> None:
    assert ChunkPolicy.model_validate({}).chunk_max_chars == 600
    with pytest.raises(ValidationError, match="chunk_min_chars"):
        ChunkPolicy(chunk_min_chars=500, chunk_max_chars=400)
    with pytest.raises(ValidationError):
        ChunkPolicy(chunk_max_chars=3000, paragraph_max_chars=2000)


def test_retrieval_defaults_merge_options() -> None:
    defaults = RetrievalDefaults(top_n=8, rerank_threshold=0.3)
    merged = defaults.merged(RetrievalOptions(top_n=3, rrf_k=10, rerank=False))
    assert (merged.top_n, merged.rrf_k, merged.rerank_threshold) == (3, 10, 0.3)
    assert defaults.merged(None) is defaults
    assert RetrievalDefaults.model_validate({}).token_budget == 3000
    with pytest.raises(ValidationError):
        RetrievalOptions(top_n=0)


def test_compute_write_set_order_and_nulls() -> None:
    assert compute_write_set(1, None, None) == (1,)
    assert compute_write_set(1, 2, None) == (1, 2)
    assert compute_write_set(2, None, 1) == (2, 1)
    assert compute_write_set(1, 2, 3) == (1, 2, 3)


def test_space_layout_validates_inputs_used_in_sql() -> None:
    layout = SpaceLayout(space_id=7, dims=1024, vector_type="vector")
    assert partition_name(7) == "kb_chunk_vector_s7"
    assert vector_expr(layout) == "embedding::vector(1024)"
    assert vector_expr(layout, "v.embedding") == "v.embedding::vector(1024)"
    assert query_cast(layout, "q1") == "CAST(:q1 AS vector(1024))"
    halfvec = SpaceLayout(space_id=1, dims=4000, vector_type="halfvec")
    assert halfvec.ops_class == "halfvec_cosine_ops"
    for space_id, dims, vector_type in ((0, 8, "vector"), (1, 2001, "vector"), (1, 8, "bit")):
        with pytest.raises(ValueError):
            SpaceLayout(space_id=space_id, dims=dims, vector_type=cast(Any, vector_type))
    with pytest.raises(ValueError, match="标识符"):
        vector_expr(layout, "embedding; DROP TABLE x")


def test_vector_literal_format() -> None:
    assert vector_literal([0.1, -2.0, 1e-9]) == "[0.1,-2,1e-09]"
    for bad in ([], [math.nan], [math.inf]):
        with pytest.raises(ValueError):
            vector_literal(bad)


def test_embedding_space_dims_must_be_indexable() -> None:
    base = {"name": "s", "model_id": "m", "model_version": "v1", "input_format": "text"}
    EmbeddingSpaceCreateIn.model_validate({**base, "dims": 2000, "vector_type": "vector"})
    EmbeddingSpaceCreateIn.model_validate({**base, "dims": 4000, "vector_type": "halfvec"})
    with pytest.raises(ValidationError, match="halfvec"):
        EmbeddingSpaceCreateIn.model_validate({**base, "dims": 3072, "vector_type": "vector"})


def test_parse_job_handle_roundtrip_has_no_secrets() -> None:
    handle = DocumentParseJobHandle(
        provider_id="p",
        model_id="m",
        model_name="paddle-vl-parser",
        protocol=ProtocolKind.BAIDU_DOC_PARSE,
        credential_id="c",
        endpoint_url="https://aip.baidubce.com",
        status=AsyncJobStatus.RUNNING,
        upstream_job_id="task-1",
        page_count=3,
        attribution=AttributionContext(user_id="u1", max_data_residency=DataResidency.INTERNAL),
    )
    dumped = handle.dump()
    assert DocumentParseJobHandle.load(dumped) == handle
    assert "access_token" not in repr(dumped)
