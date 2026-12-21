"""文档解析作业编排：驻留校验、候选切换规则、轮询钉死模型、错误码语义与结果收尾。"""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from app.model_hub.adapters import baidu_doc_parse
from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    CredentialStatus,
    DataResidency,
    DocumentParseJobRequest,
    ModelCategory,
    ModelGatewayError,
    SovereigntyViolationError,
)
from app.model_hub.schemas import ModelCreateIn, ModelRouteCreateIn, ProviderCreateIn
from tests.helpers.model_hub_doc_jobs_baidu import (
    PADDLE,
    PAGE_PRICE_CNY,
    PDF_BYTES,
    TASK_ID,
    UNLIMITED,
    BaiduEnv,
    ScriptedBaidu,
    build_baidu_env,
    error_body,
    query_body,
    reply,
    submit_body,
    success_query_body,
)

pytestmark = pytest.mark.unit


def _request(
    target: str,
    *,
    file_bytes: bytes = PDF_BYTES,
    attribution: AttributionContext | None = None,
) -> DocumentParseJobRequest:
    return DocumentParseJobRequest(
        model_or_route=target,
        file_bytes=file_bytes,
        filename="a.pdf",
        attribution=attribution or AttributionContext(),
    )


async def _two_model_route(fake: ScriptedBaidu) -> tuple[BaiduEnv, str]:
    # 主备模型各挂一个供应商（按模型冷却以前的绕法，照常能用）；
    # 主备共用一把凭据的情形见 test_model_hub_cooldown_scope.py
    env = await build_baidu_env(
        httpx.MockTransport(fake), models=(PADDLE, UNLIMITED), separate_providers=True
    )
    route = await env.svc.create_route(
        ModelRouteCreateIn(
            alias="@doc-ocr",
            category=ModelCategory.OCR_DOC,
            primary_model_id=env.model_ids[PADDLE],
            fallback_model_ids=[env.model_ids[UNLIMITED]],
        )
    )
    return env, route.alias


async def test_internal_residency_rejects_cloud_parser_before_any_request() -> None:
    fake = ScriptedBaidu()
    env = await build_baidu_env(httpx.MockTransport(fake))
    internal = AttributionContext(max_data_residency=DataResidency.INTERNAL)

    with pytest.raises(SovereigntyViolationError):
        await env.svc.submit_document_parse_job(
            _request(env.model_ids[PADDLE], attribution=internal)
        )
    assert fake.requests == []


@pytest.mark.parametrize("code", [18, 17, 19, 282005])
async def test_submit_falls_back_when_upstream_refuses_before_creating_job(code: int) -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(error_body(code)))
    fake.queue(UNLIMITED, "submit", reply(submit_body("task-backup")))
    env, alias = await _two_model_route(fake)

    handle = await env.svc.submit_document_parse_job(_request(alias))
    assert handle.model_id == env.model_ids[UNLIMITED]
    assert handle.upstream_job_id == "task-backup"
    primary = await env.store.get_provider(env.provider_ids[0])
    assert primary is not None
    # 限流短冷却、额度用尽长冷却都是模型级：只记 Key 池，不写凭据行
    assert primary.credentials[0].status == CredentialStatus.ENABLED


async def test_request_error_code_does_not_fall_back() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(error_body(282003, "missing parameters")))
    env, alias = await _two_model_route(fake)

    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(alias))
    assert exc_info.value.code == "BAIDU_DOC_PARSE_REJECTED"
    assert exc_info.value.status_code == 400
    assert fake.calls("submit", UNLIMITED) == []


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (282000, "MODEL_UPSTREAM_UNAVAILABLE"),
        (2, "MODEL_UPSTREAM_UNAVAILABLE"),
        (6, "MODEL_AUTH_INVALID"),
    ],
)
async def test_transient_and_permission_codes(code: int, expected: str) -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(error_body(code)))
    env = await build_baidu_env(httpx.MockTransport(fake))
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    assert exc_info.value.code == expected


async def test_submit_timeout_is_not_resubmitted_to_backup() -> None:
    def _timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out", request=request)

    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", _timeout)
    env, alias = await _two_model_route(fake)

    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(alias))
    assert exc_info.value.request_possibly_sent is True
    assert len(fake.calls("submit")) == 1


async def test_submit_without_task_id_is_not_resubmitted() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply({"log_id": 1, "result": {}}))
    env, alias = await _two_model_route(fake)
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(alias))
    assert exc_info.value.request_possibly_sent is True
    assert fake.calls("submit", UNLIMITED) == []


async def test_unsupported_protocol_returns_501() -> None:
    fake = ScriptedBaidu()
    env = await build_baidu_env(httpx.MockTransport(fake))
    qwen = await env.svc.create_provider(
        ProviderCreateIn(preset_key="qwen", name="百炼", initial_api_key="sk-qwen-123456")
    )
    vl = await env.svc.create_model(
        ModelCreateIn(
            provider_id=qwen.id,
            category=ModelCategory.OCR_DOC,
            model_name="qwen-vl-ocr",
            display_name="通义 OCR",
        )
    )
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(vl.id))
    assert exc_info.value.code == "DOC_PARSE_JOB_UNSUPPORTED"
    assert exc_info.value.status_code == 501
    assert fake.requests == []


async def test_poll_stays_on_submitted_model_when_upstream_fails() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(error_body(282000, "internal error")))
    fake.queue(PADDLE, "query", reply(query_body("pending")))
    env, alias = await _two_model_route(fake)

    handle = await env.svc.submit_document_parse_job(_request(alias))
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.poll_document_parse_job(handle)
    assert exc_info.value.status_code == 503
    assert fake.calls("query", UNLIMITED) == []

    pending = await env.svc.poll_document_parse_job(handle)
    assert pending.handle.status == AsyncJobStatus.PENDING
    assert form_task_ids(fake) == [TASK_ID, TASK_ID]


def form_task_ids(fake: ScriptedBaidu) -> list[str]:
    return [r.content.decode().removeprefix("task_id=") for r in fake.calls("query")]


async def test_repoll_of_succeeded_handle_is_not_billed_twice() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body(pages=3)), reply(success_query_body(3)))
    env = await build_baidu_env(httpx.MockTransport(fake))

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    first = await env.svc.poll_document_parse_job(handle)
    second = await env.svc.poll_document_parse_job(first.handle)
    assert first.handle.cost_cny == pytest.approx(3 * PAGE_PRICE_CNY)
    assert second.handle.cost_cny == first.handle.cost_cny
    assert second.blocks == first.blocks
    assert len(env.store.usage_logs) == 1


async def test_missing_cost_page_num_bills_estimated_page_count() -> None:
    fake = ScriptedBaidu()
    body = success_query_body()
    body["result"].pop("cost_page_num")
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(body))
    env = await build_baidu_env(httpx.MockTransport(fake))

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    done = await env.svc.poll_document_parse_job(handle)
    [usage] = env.store.usage_logs
    assert usage.unit_quantity == done.handle.page_count == 2
    assert usage.estimated_usage is True


@pytest.mark.parametrize(
    ("result_url", "body", "code"),
    [
        ("https://evil.example.com/r.json", b"{}", "DOC_PARSE_RESULT_HOST_REJECTED"),
        ("http://bj.bcebos.com/r.json", b"{}", "DOC_PARSE_RESULT_HOST_REJECTED"),
        ("https://bj.bcebos.com.evil.cn/r.json", b"{}", "DOC_PARSE_RESULT_HOST_REJECTED"),
        ("", b"{}", "DOC_PARSE_RESULT_MISSING"),
        ("https://bj.bcebos.com/r.json", b"not json", "DOC_PARSE_RESULT_INVALID"),
        ("https://bj.bcebos.com/r.json", b'{"no_pages": 1}', "DOC_PARSE_RESULT_INVALID"),
    ],
)
async def test_unusable_result_fails_job_but_keeps_billing(
    result_url: str, body: bytes, code: str
) -> None:
    fake = ScriptedBaidu(result_body=body)
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body(pages=2, url=result_url)))
    env = await build_baidu_env(httpx.MockTransport(fake))

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    failed = await env.svc.poll_document_parse_job(handle)
    assert failed.handle.status == AsyncJobStatus.FAILED
    assert failed.handle.error_code == code
    assert failed.blocks == ()
    # 上游已按页扣费：照记计量，状态标为 error
    [usage] = env.store.usage_logs
    assert (usage.status, usage.error_code, usage.unit_quantity) == ("error", code, 2)
    if result_url.startswith("https://evil") or result_url.startswith("http://"):
        assert fake.calls("result") == []


async def test_custom_result_host_suffixes_from_model_api_options() -> None:
    fake = ScriptedBaidu(result_body=json.dumps({"pages": []}).encode())
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(
        PADDLE,
        "query",
        reply(success_query_body(pages=0, url="https://files.mirror.bcebos.com/r.json")),
    )
    env = await build_baidu_env(
        httpx.MockTransport(fake), api_options={"result_host_suffixes": ["mirror.bcebos.com"]}
    )
    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    done = await env.svc.poll_document_parse_job(handle)
    assert done.handle.status == AsyncJobStatus.SUCCEEDED
    assert done.handle.page_count == 0


@pytest.mark.parametrize("status", [500, 503, 429])
async def test_result_download_server_error_is_retryable(status: int) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.endswith("bcebos.com"):
            return httpx.Response(status, content=b"busy")
        return fake(request)

    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body()))
    env = await build_baidu_env(httpx.MockTransport(_handler))

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.poll_document_parse_job(handle)
    assert exc_info.value.status_code == 503
    assert env.store.usage_logs == []


async def test_result_download_expired_url_fails_job() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host.endswith("bcebos.com"):
            return httpx.Response(403, content=b"<Error>RequestExpired</Error>")
        return fake(request)

    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body()))
    env = await build_baidu_env(httpx.MockTransport(_handler))
    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    failed = await env.svc.poll_document_parse_job(handle)
    assert failed.handle.error_code == "DOC_PARSE_RESULT_UNAVAILABLE"


async def test_oversized_result_fails_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(baidu_doc_parse, "MAX_RESULT_BYTES", 16)
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body()))
    env = await build_baidu_env(httpx.MockTransport(fake))
    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    failed = await env.svc.poll_document_parse_job(handle)
    assert failed.handle.error_code == "DOC_PARSE_RESULT_TOO_LARGE"


async def test_unknown_status_is_treated_as_running() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(query_body("queueing")))
    env = await build_baidu_env(httpx.MockTransport(fake))
    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    polled = await env.svc.poll_document_parse_job(handle)
    assert polled.handle.status == AsyncJobStatus.RUNNING


async def test_file_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = ScriptedBaidu()
    env = await build_baidu_env(httpx.MockTransport(fake))
    target = env.model_ids[PADDLE]
    with pytest.raises(ModelGatewayError) as empty:
        await env.svc.submit_document_parse_job(_request(target, file_bytes=b""))
    assert empty.value.code == "DOC_PARSE_FILE_EMPTY"

    monkeypatch.setattr(baidu_doc_parse, "MAX_FILE_DATA_BYTES", 8)
    with pytest.raises(ModelGatewayError) as large:
        await env.svc.submit_document_parse_job(_request(target))
    assert (large.value.code, large.value.status_code) == ("DOC_PARSE_FILE_TOO_LARGE", 413)
    assert fake.calls("submit") == []


async def test_poll_guards_on_handle() -> None:
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    env = await build_baidu_env(httpx.MockTransport(fake))
    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))

    with pytest.raises(ModelGatewayError) as missing:
        await env.svc.poll_document_parse_job(replace(handle, upstream_job_id=None))
    assert missing.value.code == "DOC_PARSE_JOB_ID_MISSING"
    with pytest.raises(ModelGatewayError) as gone:
        await env.svc.poll_document_parse_job(replace(handle, model_id="mdl_missing"))
    assert (gone.value.code, gone.value.status_code) == ("DOC_PARSE_JOB_MODEL_GONE", 404)
