"""文档解析作业句柄落库再读回：归属（知识库、文档、用途）和请求目标不能丢。"""

from __future__ import annotations

import json

import pytest

from app.model_hub.domain import AttributionContext
from app.model_hub.domain.enums import AsyncJobStatus, ProtocolKind, UsagePurpose
from app.model_hub.domain.multimodal_ir import DocumentParseJobHandle

pytestmark = pytest.mark.unit


def _handle(
    attribution: AttributionContext | None = None, requested_target: str | None = None
) -> DocumentParseJobHandle:
    return DocumentParseJobHandle(
        provider_id="prov-1",
        model_id="model-1",
        model_name="paddleocr-vl",
        protocol=ProtocolKind.BAIDU_DOC_PARSE,
        credential_id="cred-1",
        endpoint_url="https://example.invalid/ocr",
        status=AsyncJobStatus.RUNNING,
        upstream_job_id="job-1",
        attribution=attribution or AttributionContext(),
        requested_target=requested_target,
    )


def test_round_trip_keeps_attribution_and_requested_target() -> None:
    handle = _handle(
        attribution=AttributionContext(
            user_id="u-1",
            kb_id="kb-1",
            document_id="doc-1",
            purpose=UsagePurpose.OCR,
        ),
        requested_target="@ocr",
    )
    loaded = DocumentParseJobHandle.load(json.loads(json.dumps(handle.dump())))
    assert loaded == handle
    assert loaded.attribution.kb_id == "kb-1"
    assert loaded.attribution.document_id == "doc-1"
    assert loaded.attribution.purpose is UsagePurpose.OCR
    assert loaded.requested_target == "@ocr"


def test_legacy_handle_without_new_fields_still_loads() -> None:
    legacy = _handle().dump()
    legacy.pop("requested_target")
    for key in ("kb_id", "document_id", "purpose"):
        legacy["attribution"].pop(key)
    loaded = DocumentParseJobHandle.load(legacy)
    assert loaded.requested_target is None
    assert loaded.attribution.kb_id is None
    assert loaded.attribution.purpose is None


def test_unknown_purpose_is_treated_as_unlabeled() -> None:
    dumped = _handle(attribution=AttributionContext(purpose=UsagePurpose.OCR)).dump()
    dumped["attribution"]["purpose"] = "renamed_purpose"
    assert DocumentParseJobHandle.load(dumped).attribution.purpose is None
