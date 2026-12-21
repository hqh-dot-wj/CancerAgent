"""百度文档解析作业契约回放：按顺序回放换令牌、提交、查询、下载结果，逐个核对请求与归一化结果。

回放数据按官方文档构造（调不到真实接口）：
- 换令牌：https://ai.baidu.com/ai-doc/REFERENCE/Ck3dwjhhu
- PaddleOCR-VL：https://cloud.baidu.com/doc/OCR/s/7mh8u7ruk
- Unlimited-OCR：https://cloud.baidu.com/doc/OCR/s/fmr1p39gb
- 通用错误码：https://ai.baidu.com/ai-doc/OCR/zkibizyhz
"""

from __future__ import annotations

import base64
import json

import pytest

from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    BillingUnit,
    DocumentParseJobHandle,
    DocumentParseJobRequest,
    LayoutKind,
    ParsedLayoutBlock,
    ProtocolKind,
)
from tests.helpers.http_recorder import ReplayTransport
from tests.helpers.model_hub_doc_jobs_baidu import (
    BASE,
    IMAGE_REGION,
    PADDLE,
    PADDLE_RESULT,
    PAGE_PRICE_CNY,
    PDF_BYTES,
    RESULT_URL,
    TASK_ID,
    TOKEN,
    TOKEN_2,
    UNLIMITED,
    UNLIMITED_RESULT,
    assert_no_secrets,
    build_baidu_env,
    error_body,
    exchange,
    form_of,
    query_body,
    submit_body,
    success_query_body,
    task_url,
    token_body,
    token_url,
)

pytestmark = pytest.mark.contract


def _request(model_id: str) -> DocumentParseJobRequest:
    return DocumentParseJobRequest(
        model_or_route=model_id,
        file_bytes=PDF_BYTES,
        filename="reports/季度报告.pdf",
        attribution=AttributionContext(user_id="u-uploader"),
    )


async def test_paddle_vl_submit_poll_success_replay() -> None:
    replay = ReplayTransport(
        [
            exchange("POST", token_url(), token_body()),
            exchange("POST", task_url(PADDLE), submit_body()),
            exchange("POST", task_url(PADDLE, query=True), query_body("running")),
            exchange("POST", task_url(PADDLE, query=True), success_query_body(pages=2)),
            exchange("GET", RESULT_URL, PADDLE_RESULT),
        ]
    )
    env = await build_baidu_env(replay)

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    assert handle.status == AsyncJobStatus.PENDING
    assert handle.upstream_job_id == TASK_ID
    assert handle.protocol == ProtocolKind.BAIDU_DOC_PARSE
    assert handle.model_name == PADDLE
    assert handle.credential_id is not None
    assert handle.endpoint_url == BASE

    token_req, submit_req = replay.recorded_requests[0], replay.recorded_requests[1]
    # 换令牌：参数全在查询串，请求体为空
    assert token_req.content == b""
    assert token_req.headers["content-type"] == "application/json"
    assert submit_req.headers["content-type"] == "application/x-www-form-urlencoded"
    form = form_of(submit_req)
    assert base64.b64decode(form["file_data"]) == PDF_BYTES
    assert form["file_name"] == "季度报告.pdf"
    assert form["merge_tables"] == "true"
    assert form["relevel_titles"] == "true"
    assert "access_token" not in form

    running = await env.svc.poll_document_parse_job(handle)
    assert running.handle.status == AsyncJobStatus.RUNNING
    assert running.blocks == ()
    assert env.store.usage_logs == []
    assert form_of(replay.recorded_requests[2]) == {"task_id": TASK_ID}

    done = await env.svc.poll_document_parse_job(running.handle)
    assert replay.remaining == 0
    assert done.handle.status == AsyncJobStatus.SUCCEEDED
    assert done.handle.page_count == 2
    assert done.handle.cost_cny == pytest.approx(2 * PAGE_PRICE_CNY)
    # 结果下载不带任何鉴权头
    assert "authorization" not in replay.recorded_requests[4].headers
    assert done.blocks == (
        ParsedLayoutBlock(0, LayoutKind.HEADER, "内部资料"),
        ParsedLayoutBlock(0, LayoutKind.TITLE, "2026 年第三季度经营报告", level=1),
        ParsedLayoutBlock(0, LayoutKind.TITLE, "一、营收概况", level=3),
        ParsedLayoutBlock(0, LayoutKind.TEXT, "本季度营收稳步增长。"),
        ParsedLayoutBlock(
            0, LayoutKind.TABLE, "| 项目 | 金额 |\n| --- | --- |\n| 营收 | 12.5 亿 |"
        ),
        ParsedLayoutBlock(0, LayoutKind.CAPTION, "表 1 营收构成"),
        ParsedLayoutBlock(0, LayoutKind.FOOTER, "1"),
        ParsedLayoutBlock(1, LayoutKind.TITLE, "二、成本", level=2),
        ParsedLayoutBlock(1, LayoutKind.FORMULA, "C = F + V"),
        ParsedLayoutBlock(1, LayoutKind.CODE, "for i in rows: sum"),
        ParsedLayoutBlock(1, LayoutKind.IMAGE, "", region=IMAGE_REGION),
        ParsedLayoutBlock(1, LayoutKind.CAPTION, "图 1 成本趋势"),
        ParsedLayoutBlock(1, LayoutKind.OTHER, "财务专用章"),
        ParsedLayoutBlock(1, LayoutKind.FOOTER, "注：未经审计"),
    )

    [usage] = env.store.usage_logs
    assert usage.billing_unit == BillingUnit.PAGES.value
    assert usage.unit_quantity == 2
    assert usage.estimated_usage is False
    assert usage.category == "ocr_doc"
    assert usage.user_id == "u-uploader"
    assert usage.status == "ok"

    # 句柄可落库再恢复，且不含令牌、AK、SK
    dumped = done.handle.dump()
    assert DocumentParseJobHandle.load(json.loads(json.dumps(dumped))) == done.handle
    assert_no_secrets(json.dumps(dumped, ensure_ascii=False))


async def test_unlimited_ocr_options_whitelist_and_types_replay() -> None:
    replay = ReplayTransport(
        [
            exchange("POST", token_url(), token_body()),
            exchange("POST", task_url(UNLIMITED), submit_body()),
            exchange("POST", task_url(UNLIMITED, query=True), success_query_body(pages=1)),
            exchange("GET", RESULT_URL, UNLIMITED_RESULT),
        ]
    )
    options = {
        "parse_options": {
            "erase_seal": True,
            "split_page_request": 0,
            "merge_tables": True,
            "need_pdffile_data": True,
            "pdf_password": "不放行",
        }
    }
    env = await build_baidu_env(replay, models=(UNLIMITED,), api_options=options)

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[UNLIMITED]))
    form = form_of(replay.recorded_requests[1])
    # Unlimited-OCR 文档没有 merge_tables、relevel_titles；白名单外的选项一律不发
    assert set(form) == {"file_data", "file_name", "erase_seal", "split_page_request"}
    assert form["erase_seal"] == "true"
    assert form["split_page_request"] == "0"

    done = await env.svc.poll_document_parse_job(handle)
    assert done.handle.status == AsyncJobStatus.SUCCEEDED
    assert done.blocks == (
        ParsedLayoutBlock(0, LayoutKind.TITLE, "采购合同", level=1),
        ParsedLayoutBlock(0, LayoutKind.TITLE, "第一条", level=2),
        ParsedLayoutBlock(0, LayoutKind.TEXT, "见附件一"),
        ParsedLayoutBlock(0, LayoutKind.FORMULA, "P = Q × U"),
        ParsedLayoutBlock(0, LayoutKind.CAPTION, "附图"),
        ParsedLayoutBlock(0, LayoutKind.FOOTER, "第 1 页"),
        ParsedLayoutBlock(0, LayoutKind.OTHER, "其他"),
    )
    assert done.handle.cost_cny == pytest.approx(PAGE_PRICE_CNY)


@pytest.mark.parametrize("expired_code", [110, 111])
async def test_rejected_token_is_refreshed_once_replay(expired_code: int) -> None:
    replay = ReplayTransport(
        [
            exchange("POST", token_url(), token_body(TOKEN)),
            exchange("POST", task_url(PADDLE, TOKEN), error_body(expired_code, "Access token")),
            exchange("POST", token_url(), token_body(TOKEN_2)),
            exchange("POST", task_url(PADDLE, TOKEN_2), submit_body()),
        ]
    )
    env = await build_baidu_env(replay)

    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))
    assert replay.remaining == 0
    assert handle.upstream_job_id == TASK_ID
    assert handle.status == AsyncJobStatus.PENDING


async def test_failed_task_ends_job_without_billing_replay() -> None:
    replay = ReplayTransport(
        [
            exchange("POST", token_url(), token_body()),
            exchange("POST", task_url(PADDLE), submit_body()),
            exchange(
                "POST",
                task_url(PADDLE, query=True),
                query_body("failed", task_error="file is encrypted"),
            ),
        ]
    )
    env = await build_baidu_env(replay)
    handle = await env.svc.submit_document_parse_job(_request(env.model_ids[PADDLE]))

    failed = await env.svc.poll_document_parse_job(handle)
    assert failed.handle.status == AsyncJobStatus.FAILED
    assert failed.handle.error_code == "DOC_PARSE_TASK_FAILED"
    assert failed.handle.error_detail == "file is encrypted"
    assert failed.blocks == ()
    assert env.store.usage_logs == []

    # 失败是终态：再轮询不发请求（回放队列已空，多发一个请求就会报错）
    again = await env.svc.poll_document_parse_job(failed.handle)
    assert again.handle == failed.handle
