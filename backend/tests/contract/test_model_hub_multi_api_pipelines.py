"""全类型大模型 API 链路底座契约测试。

覆盖：
1. 同一供应商混挂 OpenAI Responses API (/v1/responses) 与 Chat Completions + 跨代协议降级；
2. Azure deployment + api-version 路由、AWS SigV4 动态请求签名、OAuth2 短期 Token 缓存；
3. 语音二进制管道（STT multipart 按秒计费 + TTS 二进制流按字符计费 + 多 Key 429 秒切）；
4. 版面文档解析 OCR（内网自建 MinerU 按页计费 + 故障自动降级视觉大模型 OCR）；
5. 内容安全审核（Moderation）、百炼万相异步生图（自动转存平台内网 S3）与实时语音 WebSocket 票据。
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

import httpx
import pytest

from app.core.crypto import EnvelopeCipher
from app.core.utils.json_util import loads
from app.model_hub.adapters import OAuth2TokenCache
from app.model_hub.domain import (
    AsyncJobStatus,
    AttributionContext,
    AuthType,
    BillingUnit,
    CanonicalMessage,
    ChatRequest,
    DataResidency,
    DocumentParseRequest,
    MediaJobSubmitRequest,
    ModelCapability,
    ModelCategory,
    ModelGatewayError,
    ModerationRequest,
    ProtocolKind,
    RealtimeSessionRequest,
    ReasoningConfig,
    ReasoningEffort,
    SovereigntyViolationError,
    SpeechSynthesizeRequest,
    SpeechTranscribeRequest,
    ToolSpec,
)
from app.model_hub.gateway import ModelGateway
from app.model_hub.schemas import (
    CredentialCreateIn,
    ModelCreateIn,
    PricingConfigIn,
    ProviderCreateIn,
)
from app.model_hub.service import ModelHubService
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


def _new_cipher() -> EnvelopeCipher:
    return EnvelopeCipher(active_version=1, key_ring={1: "multi-api-test-master-key-32byte"})


class InMemoryObjectStorage:
    """同时满足读取与写入端口的内存对象存储测试桩。"""

    def __init__(self, initial: dict[str, bytes] | None = None) -> None:
        self.objects: dict[str, bytes] = dict(initial or {})
        self.content_types: dict[str, str] = {}

    async def get_bytes(self, key: str) -> bytes:
        return self.objects[key]

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        self.objects[key] = data
        self.content_types[key] = content_type
        return {"key": key, "size": len(data)}


@pytest.mark.contract
async def test_same_provider_openai_responses_api_and_cross_generation_fallback() -> None:
    """同一 OpenAI 供应商下混挂 /v1/responses 与 /v1/chat/completions，并支持跨代协议无缝降级。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    requests_log: list[tuple[str, dict[str, Any]]] = []
    fail_responses_endpoint = False

    def _handler(request: httpx.Request) -> httpx.Response:
        body = loads(request.content)
        url = str(request.url)
        requests_log.append((url, body))

        if url.endswith("/responses"):
            if fail_responses_endpoint:
                return httpx.Response(503, json={"error": {"message": "responses overloaded"}})
            if body.get("stream"):
                sse = (
                    'data: {"type":"response.created","response":{"id":"resp_stream_01"}}\n\n'
                    'data: {"type":"response.reasoning_summary_text.delta",'
                    '"delta":"先思考步骤"}\n\n'
                    'data: {"type":"response.output_item.added","output_index":1,'
                    '"item":{"type":"function_call","call_id":"fc_99","name":"calc"}}\n\n'
                    'data: {"type":"response.function_call_arguments.delta","output_index":1,'
                    '"delta":"{\\"x\\":7}"}\n\n'
                    'data: {"type":"response.completed","response":{"id":"resp_stream_01",'
                    '"usage":{"input_tokens":18,"output_tokens":14,'
                    '"output_tokens_details":{"reasoning_tokens":6}}}}\n\n'
                )
                return httpx.Response(
                    200,
                    headers={"content-type": "text/event-stream"},
                    content=sse.encode(),
                )
            return httpx.Response(
                200,
                json={
                    "id": "resp_sync_01",
                    "status": "completed",
                    "output": [
                        {"type": "reasoning", "summary": [{"text": "推理摘要"}]},
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": "Responses同步结果"}],
                        },
                    ],
                    "usage": {
                        "input_tokens": 15,
                        "output_tokens": 12,
                        "output_tokens_details": {"reasoning_tokens": 4},
                    },
                },
            )

        # 降级命中经典 /chat/completions
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "ChatCompletions降级接管"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 15, "completion_tokens": 8},
            },
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    oai = await svc.create_provider(
        ProviderCreateIn(preset_key="openai", name="OpenAI统一账号", initial_api_key="sk-oai-main")
    )
    o4_responses = await svc.create_model(
        ModelCreateIn(
            provider_id=oai.id,
            category=ModelCategory.LLM,
            model_name="o4-mini",
            display_name="o4-mini (Responses)",
            protocol_override=ProtocolKind.OPENAI_RESPONSES,
            capabilities=[
                ModelCapability.TEXT,
                ModelCapability.STREAMING,
                ModelCapability.REASONING,
                ModelCapability.TOOL_CALL,
            ],
        )
    )
    gpt41_classic = await svc.create_model(
        ModelCreateIn(
            provider_id=oai.id,
            category=ModelCategory.LLM,
            model_name="gpt-4.1",
            display_name="GPT-4.1 (ChatCompletions)",
            capabilities=[ModelCapability.TEXT, ModelCapability.STREAMING],
        )
    )

    # 0. 默认数据驻留边界为 DOMESTIC，未显式许可出境时调用 OpenAI 境外模型必须 Fail-Closed 拦截
    with pytest.raises(SovereigntyViolationError):
        await svc.chat(
            ChatRequest(
                model_or_route=o4_responses.id,
                messages=(CanonicalMessage.user("默认禁止出境"),),
            )
        )

    overseas_attr = AttributionContext(max_data_residency=DataResidency.OVERSEAS)

    # 1. 同步调用 Responses API，验证 instructions、input 结构与 upstream_response_id
    r1 = await svc.chat(
        ChatRequest(
            model_or_route=o4_responses.id,
            messages=(CanonicalMessage.system("严谨回答"), CanonicalMessage.user("第一问")),
            reasoning=ReasoningConfig(enabled=True, effort=ReasoningEffort.HIGH),
            attribution=overseas_attr,
        )
    )
    assert requests_log[0][0] == "https://api.openai.com/v1/responses"
    assert requests_log[0][1]["instructions"] == "严谨回答"
    assert requests_log[0][1]["reasoning"] == {"effort": "high", "summary": "auto"}
    assert r1.text == "Responses同步结果"
    assert r1.reasoning_text == "推理摘要"
    assert r1.upstream_response_id == "resp_sync_01"

    # 2. 流式调用 Responses API，验证工具碎片拼接与 response_id
    stream_evs = [
        ev
        async for ev in svc.chat_stream(
            ChatRequest(
                model_or_route=o4_responses.id,
                previous_response_id="resp_sync_01",
                messages=(CanonicalMessage.user("调用计算器"),),
                tools=(
                    ToolSpec(
                        name="calc",
                        description="计算",
                        input_schema={"type": "object", "properties": {"x": {"type": "integer"}}},
                    ),
                ),
                attribution=overseas_attr,
            )
        )
    ]
    assert requests_log[1][1]["previous_response_id"] == "resp_sync_01"
    end_ev = stream_evs[-1]
    assert end_ev.kind == "stream.end"
    assert end_ev.response is not None
    assert end_ev.response.upstream_response_id == "resp_stream_01"
    assert len(end_ev.response.tool_calls) == 1
    assert loads(end_ev.response.tool_calls[0].arguments_json) == {"x": 7}

    # 3. Responses 端点故障 503 -> 无缝降级到同供应商经典 gpt-4.1，且自动剥离 previous_response_id
    fail_responses_endpoint = True
    r_fallback = await svc.chat(
        ChatRequest(
            model_or_route=o4_responses.id,
            fallback_models=(gpt41_classic.id,),
            previous_response_id="resp_stream_01",
            messages=(CanonicalMessage.user("继续追问"),),
            attribution=overseas_attr,
        )
    )
    assert r_fallback.text == "ChatCompletions降级接管"
    assert r_fallback.route_trace.transition == "degraded"
    assert requests_log[-1][0] == "https://api.openai.com/v1/chat/completions"
    assert "previous_response_id" not in requests_log[-1][1]


@pytest.mark.contract
async def test_azure_routing_and_dynamic_aws_sigv4_and_oauth2_auth() -> None:
    """校验 Azure deployment+api-version 路由、AWS SigV4 请求签名与 OAuth2 短期 Token 缓存。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    oauth_cache = OAuth2TokenCache()
    token_endpoint_calls = 0
    seen_requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_endpoint_calls
        url = str(request.url)
        if url == "https://idp.enterprise.example.com/oauth2/token":
            token_endpoint_calls += 1
            return httpx.Response(
                200,
                json={"access_token": "dyn-jwt-token-777", "expires_in": 3600},
            )
        seen_requests.append(request)
        if "/messages" in url:
            return httpx.Response(
                200,
                json={
                    "content": [{"type": "text", "text": "Bedrock SigV4 OK"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 6, "output_tokens": 4},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Azure/OAuth OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 6, "completion_tokens": 4},
            },
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        oauth_cache=oauth_cache,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    # 1. Azure OpenAI deployment + api-version
    az_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="azure_openai",
            name="企业Azure生产域",
            base_url="https://corp-ai.openai.azure.com/openai",
            initial_api_key="az-key-8899",
        )
    )
    az_model = await svc.create_model(
        ModelCreateIn(
            provider_id=az_prov.id,
            category=ModelCategory.LLM,
            model_name="gpt-4.1",
            display_name="Azure GPT-4.1",
            api_options={"deployment": "gpt41-eastus", "api_version": "2025-03-01-preview"},
            capabilities=[ModelCapability.TEXT],
        )
    )
    overseas_attr = AttributionContext(max_data_residency=DataResidency.OVERSEAS)
    r_az = await svc.chat(
        ChatRequest(
            model_or_route=az_model.id,
            messages=(CanonicalMessage.user("hi"),),
            attribution=overseas_attr,
        )
    )
    assert r_az.text == "Azure/OAuth OK"
    assert str(seen_requests[-1].url) == (
        "https://corp-ai.openai.azure.com/openai/deployments/gpt41-eastus"
        "/chat/completions?api-version=2025-03-01-preview"
    )
    assert seen_requests[-1].headers["api-key"] == "az-key-8899"

    # 2. AWS SigV4 动态请求体签名
    aws_access_key = "".join(("AKIA", "IOSFODNN7EXAMPLE"))
    sigv4_secret = json.dumps(
        {
            "access_key_id": aws_access_key,
            "secret_access_key": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            "region": "us-east-1",
            "service": "bedrock",
        }
    )
    aws_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="claude",
            name="AWS Bedrock Claude",
            auth_type=AuthType.AWS_SIGV4,
            base_url="https://bedrock-runtime.us-east-1.amazonaws.com/v1",
            initial_api_key=sigv4_secret,
        )
    )
    aws_model = await svc.create_model(
        ModelCreateIn(
            provider_id=aws_prov.id,
            category=ModelCategory.LLM,
            model_name="anthropic.claude-sonnet-4-5",
            display_name="Bedrock Claude",
            capabilities=[ModelCapability.TEXT],
        )
    )
    r_aws = await svc.chat(
        ChatRequest(
            model_or_route=aws_model.id,
            messages=(CanonicalMessage.user("hello"),),
            attribution=overseas_attr,
        )
    )
    assert r_aws.text == "Bedrock SigV4 OK"
    aws_req = seen_requests[-1]
    assert aws_req.headers["authorization"].startswith(
        f"AWS4-HMAC-SHA256 Credential={aws_access_key}/"
    )
    expected_body_sha = hashlib.sha256(aws_req.content).hexdigest()
    assert aws_req.headers["x-amz-content-sha256"] == expected_body_sha

    # 3. OAuth2 Client Credentials 动态换取与进程内缓存复用
    oauth_secret = json.dumps(
        {
            "token_url": "https://idp.enterprise.example.com/oauth2/token",
            "client_id": "agent-platform",
            "client_secret": "corp-oauth-secret",
        }
    )
    oauth_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="custom_openai",
            name="企业AI中台OAuth网关",
            auth_type=AuthType.OAUTH2_CLIENT_CREDENTIALS,
            base_url="https://ai-gw.enterprise.example.com/v1",
            initial_api_key=oauth_secret,
        )
    )
    oauth_model = await svc.create_model(
        ModelCreateIn(
            provider_id=oauth_prov.id,
            category=ModelCategory.LLM,
            model_name="corp-qwen-72b",
            display_name="中台模型",
            capabilities=[ModelCapability.TEXT],
        )
    )
    await svc.chat(
        ChatRequest(model_or_route=oauth_model.id, messages=(CanonicalMessage.user("1"),))
    )
    await svc.chat(
        ChatRequest(model_or_route=oauth_model.id, messages=(CanonicalMessage.user("2"),))
    )
    assert token_endpoint_calls == 1
    assert seen_requests[-1].headers["authorization"] == "Bearer dyn-jwt-token-777"


@pytest.mark.contract
async def test_audio_stt_tts_ocr_moderation_async_media_job_and_realtime_ticket() -> None:
    """全链路测试语音二进制流、MinerU+视觉降级 OCR、安全护栏、异步生图转存 S3 与实时会话票据。"""
    store = InMemoryModelHubStore()
    cipher = _new_cipher()
    s3 = InMemoryObjectStorage({"raw/kb1/doc1/risk.png": b"\x89PNG\r\n\x1arisk"})
    mineru_down = False
    wanx_poll_count = 0

    def _multi_handler(request: httpx.Request) -> httpx.Response:
        nonlocal wanx_poll_count
        url = str(request.url)
        auth = request.headers.get("authorization", "")

        # 语音 STT multipart 上传
        if url.endswith("/audio/transcriptions"):
            assert "multipart/form-data" in request.headers["content-type"]
            assert b"RIFFfakewav" in request.content
            return httpx.Response(
                200,
                json={
                    "text": "会议纪要第一条",
                    "duration": 30.0,
                    "language": "zh",
                    "segments": [{"start": 0.0, "end": 2.5, "text": "会议纪要第一条"}],
                },
            )

        # 语音 TTS 二进制音频流（含首把 Key 429 自动秒切第二把 Key）
        if url.endswith("/audio/speech"):
            if "sk-tts-rate-limited" in auth:
                return httpx.Response(429, json={"error": "tts rate limit"})
            return httpx.Response(
                200,
                headers={"content-type": "audio/mpeg"},
                content=b"ID3-FAKE-MP3-AUDIO-STREAM-BYTES",
            )

        # 内网自建 MinerU 版面 OCR
        if url.endswith("/api/v1/pdf/parse"):
            if mineru_down:
                return httpx.Response(503, json={"detail": "gpu worker restarting"})
            fig_b64 = base64.b64encode(b"EXTRACTED_CHART_PNG").decode("ascii")
            return httpx.Response(
                200,
                json={
                    "markdown": "# 第一章\n\n正文段落",
                    "page_count": 3,
                    "pages": [{"page_number": 1, "markdown": "# 第一章"}],
                    "images": {"fig_1.png": fig_b64},
                },
            )

        # 内容安全审核
        if url.endswith("/moderations"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "flagged": True,
                            "categories": {"violence": True, "hate": False},
                            "category_scores": {"violence": 0.96, "hate": 0.01},
                        }
                    ]
                },
            )

        # 百炼万相异步生图：提交 -> 轮询 -> 下载临时 URL
        if url.endswith("/api/v1/services/aigc/text2image/image-synthesis"):
            assert request.headers.get("x-dashscope-async") == "enable"
            return httpx.Response(
                200,
                json={"output": {"task_id": "wanx_job_2026", "task_status": "PENDING"}},
            )
        if url.endswith("/api/v1/tasks/wanx_job_2026"):
            wanx_poll_count += 1
            if wanx_poll_count == 1:
                return httpx.Response(
                    200,
                    json={"output": {"task_id": "wanx_job_2026", "task_status": "RUNNING"}},
                )
            return httpx.Response(
                200,
                json={
                    "output": {
                        "task_id": "wanx_job_2026",
                        "task_status": "SUCCEEDED",
                        "results": [{"url": "https://oss-temp.aliyuncs.com/expiring/gen1.png"}],
                    },
                    "usage": {"image_count": 1},
                },
            )
        if url == "https://oss-temp.aliyuncs.com/expiring/gen1.png":
            return httpx.Response(
                200,
                headers={"content-type": "image/png"},
                content=b"\x89PNG\r\n\x1a\nWANX_GENERATED_IMAGE_BYTES",
            )

        # 实时临时会话密钥签发端点
        if url.endswith("/realtime/sessions"):
            if "sk-oai-healthy-key" in auth or "sk-tts-rate-limited" in auth:
                return httpx.Response(
                    200,
                    json={
                        "client_secret": {
                            "value": "ek_ephemeral_client_secret_999",
                            "expires_at": 1999999999,
                        }
                    },
                )
            return httpx.Response(404, json={"error": "not supported"})

        # 视觉大模型 OCR 降级兜底 (/chat/completions)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"content": "# 视觉大模型降级提取标题\n\n表格内容"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 520, "completion_tokens": 40},
            },
        )

    gateway = ModelGateway(
        store=store,
        cipher=cipher,
        storage_fetcher=s3,
        storage_writer=s3,
        host_resolver=_public_resolver,
        transport_override=httpx.MockTransport(_multi_handler),
    )
    svc = ModelHubService(store=store, gateway=gateway, cipher=cipher)

    oai_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="openai",
            name="OpenAI多模态池",
            initial_api_key="sk-tts-rate-limited",
        )
    )
    await svc.add_credential(
        oai_prov.id,
        CredentialCreateIn(label="backup", api_key="sk-oai-healthy-key", priority=1),
    )
    qwen_prov = await svc.create_provider(
        ProviderCreateIn(preset_key="qwen", name="阿里云百炼", initial_api_key="sk-dashscope-ok")
    )
    mineru_prov = await svc.create_provider(
        ProviderCreateIn(
            preset_key="mineru",
            name="内网MinerU解析集群",
            base_url="http://10.30.0.8:8888",
        )
    )

    overseas_attr = AttributionContext(max_data_residency=DataResidency.OVERSEAS)
    # 1. STT 语音识别（按每 60 秒 0.06 元计费 -> 30 秒应为 0.03 元）
    stt_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=oai_prov.id,
            category=ModelCategory.SPEECH_STT,
            model_name="gpt-4o-transcribe",
            display_name="语音识别",
            pricing=PricingConfigIn(unit_price_cny=0.06, unit_scale=60.0),
        )
    )
    # 先用健康百炼或加有健康 Key 的池调 STT
    stt_res = await svc.transcribe(
        SpeechTranscribeRequest(
            model_or_route=stt_mdl.id,
            audio_bytes=b"RIFFfakewav",
            filename="meeting.wav",
            attribution=overseas_attr,
        )
    )
    assert stt_res.text == "会议纪要第一条"
    assert stt_res.usage.billing_unit == BillingUnit.AUDIO_SECONDS
    assert stt_res.cost_cny == 0.03

    # 2. TTS 流式语音合成（Key 1 遇 429 自动秒切 Key 2 + 按每 1000 字符 0.1 元计费）
    tts_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=oai_prov.id,
            category=ModelCategory.SPEECH_TTS,
            model_name="gpt-4o-mini-tts",
            display_name="语音合成",
            pricing=PricingConfigIn(unit_price_cny=0.1, unit_scale=1000.0),
        )
    )
    tts_res = await svc.synthesize(
        SpeechSynthesizeRequest(
            model_or_route=tts_mdl.id,
            text="欢迎使用企业智能体平台" * 10,
            attribution=overseas_attr,
        )
    )
    assert tts_res.audio_bytes == b"ID3-FAKE-MP3-AUDIO-STREAM-BYTES"
    assert tts_res.content_type == "audio/mpeg"
    assert tts_res.route_trace.transition == "key_failover"
    assert store.usage_logs[-1].billing_unit == "characters"

    # 3. 版面 OCR：首选内网自建 MinerU（每页 0.02 元，3 页 = 0.06 元）；故障自动降级千问视觉模型！
    mineru_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=mineru_prov.id,
            category=ModelCategory.OCR_DOC,
            model_name="mineru-v1",
            display_name="内网MinerU",
            pricing=PricingConfigIn(unit_price_cny=0.02, unit_scale=1.0),
        )
    )
    vlm_ocr_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=qwen_prov.id,
            category=ModelCategory.OCR_DOC,
            model_name="qwen-vl-ocr",
            display_name="千问视觉OCR备用",
            capabilities=[ModelCapability.VISION, ModelCapability.TEXT],
        )
    )
    doc_res = await svc.parse_document(
        DocumentParseRequest(
            model_or_route=mineru_mdl.id,
            fallback_models=(vlm_ocr_mdl.id,),
            file_bytes=b"%PDF-1.7-fake",
        )
    )
    assert doc_res.page_count == 3
    assert doc_res.extracted_images["fig_1.png"] == b"EXTRACTED_CHART_PNG"
    assert doc_res.cost_cny == 0.06

    mineru_down = True
    doc_fallback = await svc.parse_document(
        DocumentParseRequest(
            model_or_route=mineru_mdl.id,
            fallback_models=(vlm_ocr_mdl.id,),
            file_bytes=b"\x89PNG\r\n\x1ascan",
            mime_type="image/png",
        )
    )
    assert "视觉大模型降级提取标题" in doc_fallback.markdown
    assert doc_fallback.route_trace.transition == "degraded"

    # 4. 内容安全审核（自动内联内网存储图片送检）
    mod_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=oai_prov.id,
            category=ModelCategory.MODERATION,
            model_name="omni-moderation-latest",
            display_name="多模态安全护栏",
        )
    )
    mod_res = await svc.moderate(
        ModerationRequest(
            model_or_route=mod_mdl.id,
            text="检查图片安全性",
            image_storage_key="raw/kb1/doc1/risk.png",
            attribution=overseas_attr,
        )
    )
    assert mod_res.flagged is True
    assert mod_res.categories["violence"] is True

    # 5. 百炼通义万相异步生图（Submit -> Poll RUNNING -> Poll SUCCEEDED -> 自动转存平台内网 S3）
    wanx_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=qwen_prov.id,
            category=ModelCategory.IMAGE_GEN,
            model_name="wanx2.1-t2i-turbo",
            display_name="通义万相2.1",
            protocol_override=ProtocolKind.DASHSCOPE_ASYNC,
            pricing=PricingConfigIn(unit_price_cny=0.14, unit_scale=1.0),
        )
    )
    job = await svc.submit_media_job(
        MediaJobSubmitRequest(model_or_route=wanx_mdl.id, prompt="科技感企业数据中心海报")
    )
    assert job.status == AsyncJobStatus.PENDING
    assert job.upstream_job_id == "wanx_job_2026"

    job_running = await svc.poll_media_job(job)
    assert job_running.status == AsyncJobStatus.RUNNING

    job_done = await svc.poll_media_job(job_running)
    assert job_done.status == AsyncJobStatus.SUCCEEDED
    assert job_done.cost_cny == 0.14
    assert len(job_done.artifacts) == 1
    saved_key = job_done.artifacts[0].storage_key
    assert saved_key.startswith("generated/")
    assert s3.objects[saved_key] == b"\x89PNG\r\n\x1a\nWANX_GENERATED_IMAGE_BYTES"

    # 6. 全双工实时语音 WebSocket 票据签发（默认仅签发临时令牌，禁止外泄长期 API Key）
    rt_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=qwen_prov.id,
            category=ModelCategory.LLM,
            model_name="qwen-omni-turbo-realtime",
            display_name="千问实时语音",
            capabilities=[ModelCapability.TEXT, ModelCapability.AUDIO_IN],
        )
    )
    with pytest.raises(ModelGatewayError) as no_eph:
        await svc.issue_realtime_ticket(RealtimeSessionRequest(model_or_route=rt_mdl.id))
    assert no_eph.value.code == "REALTIME_EPHEMERAL_TOKEN_UNSUPPORTED"

    # 后端代理代连模式可显式请求 server_proxy
    proxy_ticket = await svc.issue_realtime_ticket(
        RealtimeSessionRequest(model_or_route=rt_mdl.id, delivery_mode="server_proxy")
    )
    assert proxy_ticket.ws_url.startswith("wss://dashscope.aliyuncs.com/")
    assert proxy_ticket.is_ephemeral is False
    assert "Authorization" in proxy_ticket.headers

    # 支持临时会话令牌的 OpenAI Realtime 模型返回 ek_ 短期密钥而非长期 API Key
    oai_rt_mdl = await svc.create_model(
        ModelCreateIn(
            provider_id=oai_prov.id,
            category=ModelCategory.LLM,
            model_name="gpt-4o-realtime-preview",
            display_name="OpenAI 实时语音",
            capabilities=[ModelCapability.TEXT, ModelCapability.AUDIO_IN],
        )
    )
    eph_ticket = await svc.issue_realtime_ticket(
        RealtimeSessionRequest(model_or_route=oai_rt_mdl.id, attribution=overseas_attr)
    )
    assert eph_ticket.is_ephemeral is True
    assert eph_ticket.headers["Authorization"] == "Bearer ek_ephemeral_client_secret_999"
    assert "sk-oai-healthy-key" not in eph_ticket.headers["Authorization"]
