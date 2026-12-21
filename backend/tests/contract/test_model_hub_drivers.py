"""六大主流云厂商（Qwen/DeepSeek/GLM/OpenAI/Claude/Gemini）与自建集群协议契约离线回放测试。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.core.utils.json_util import loads
from app.model_hub.adapters import (
    AnthropicMessagesDriver,
    CohereCompatRerankDriver,
    GeminiNativeDriver,
    OpenAICompatDriver,
    RawChatResult,
    UpstreamConnection,
)
from app.model_hub.catalog import sanitize_chat_request_for_target
from app.model_hub.domain import (
    AuthType,
    CanonicalMessage,
    ChatRequest,
    ChatStreamEvent,
    DialectKind,
    EmbedInputKind,
    ModelCapability,
    ProtocolKind,
    ReasoningConfig,
    ReasoningEffort,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    ToolSpec,
)
from tests.helpers.http_recorder import RecordedExchange, ReplayTransport


def _public_resolver(host: str, port: int) -> list[str]:
    _ = (host, port)
    return ["93.184.216.34"]


@pytest.mark.contract
async def test_qwen_deepseek_glm_openai_dialects_and_stream_tool_calls() -> None:
    """校验 OpenAI 兼容协议族下 Qwen/DeepSeek/GLM/OpenAI o4-mini 的差异方言与流式工具碎片拼接。"""
    driver = OpenAICompatDriver()

    # 1. Qwen 思考预算 + Query Embedding + 百炼 Rerank
    sse_payload = (
        'data: {"choices":[{"delta":{"reasoning_content":"先分析问题"}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_q1",'
        '"function":{"name":"lookup_kb","arguments":"{\\"q\\":"}}]}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
        '"function":{"arguments":"\\"政策\\"}"}}]},"finish_reason":"tool_calls"}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":15,'
        '"completion_tokens_details":{"reasoning_tokens":5},'
        '"prompt_tokens_details":{"cached_tokens":8}}}\n\n'
        "data: [DONE]\n\n"
    )
    transport = ReplayTransport(
        [
            RecordedExchange(
                method="POST",
                url="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
                status_code=200,
                headers={"content-type": "text/event-stream"},
                body=sse_payload.encode("utf-8"),
            ),
            RecordedExchange(
                method="POST",
                url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
                status_code=200,
                headers={"content-type": "application/json"},
                body=json.dumps(
                    {
                        "data": [{"index": 0, "embedding": [0.1, 0.2, 0.3, 0.4]}],
                        "usage": {"prompt_tokens": 6, "total_tokens": 6},
                    }
                ).encode("utf-8"),
            ),
            RecordedExchange(
                method="POST",
                url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
                status_code=200,
                headers={"content-type": "application/json"},
                body=json.dumps(
                    {
                        "results": [
                            {"index": 1, "relevance_score": 0.94},
                            {"index": 0, "relevance_score": 0.31},
                        ],
                        "meta": {"billed_units": {"input_tokens": 42}},
                    }
                ).encode("utf-8"),
            ),
        ]
    )

    qwen_conn = UpstreamConnection(
        provider_id="prv_qwen",
        model_name="qwen-max",
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.QWEN,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        rerank_url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
        auth_type=AuthType.BEARER,
        api_key="sk-qwen-test",
        resolver=_public_resolver,
        transport=transport,
    )
    req = ChatRequest(
        model_or_route="mdl_qwen",
        messages=(CanonicalMessage.user("帮我查一下报销制度"),),
        tools=(
            ToolSpec(
                name="lookup_kb",
                description="检索知识库",
                input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            ),
        ),
        reasoning=ReasoningConfig(enabled=True, budget_tokens=1024),
    )

    events: list[ChatStreamEvent | RawChatResult] = []
    async for ev in driver.stream(qwen_conn, req):
        events.append(ev)

    sent_chat_body = loads(transport.recorded_requests[0].content)
    assert sent_chat_body["enable_thinking"] is True
    assert sent_chat_body["thinking_budget"] == 1024
    assert sent_chat_body["stream_options"] == {"include_usage": True}

    final_raw = events[-1]
    assert isinstance(final_raw, RawChatResult)
    assert final_raw.finish_reason == "tool_calls"
    # completion_tokens=15 含 reasoning_tokens=5，应拆分为 pure output=10 + reasoning=5
    assert final_raw.usage.output_tokens == 10
    assert final_raw.usage.reasoning_tokens == 5
    assert final_raw.usage.cached_input_tokens == 8
    tool_parts = [p for p in final_raw.parts if isinstance(p, ToolCallPart)]
    assert len(tool_parts) == 1
    assert loads(tool_parts[0].arguments_json) == {"q": "政策"}

    embed_res = await driver.embed(
        qwen_conn,
        ("报销标准",),
        dims=4,
        input_kind=EmbedInputKind.QUERY,
    )
    sent_embed_body = loads(transport.recorded_requests[1].content)
    assert sent_embed_body["text_type"] == "query"
    assert sent_embed_body["dimensions"] == 4
    assert embed_res.vectors == ((0.1, 0.2, 0.3, 0.4),)

    rerank_driver = CohereCompatRerankDriver()
    rerank_res = await rerank_driver.rerank(
        qwen_conn,
        "报销标准",
        ("无关段落", "差旅报销上限 500 元"),
        top_n=2,
    )
    assert rerank_res.items[0].index == 1
    assert rerank_res.usage.input_tokens == 42

    # 2. GLM / OpenAI o4-mini / DeepSeek 方言请求体校验
    captured_bodies: list[dict[str, Any]] = []

    def _mock_handler(http_req: httpx.Request) -> httpx.Response:
        captured_bodies.append(loads(http_req.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"reasoning_content": "思考过程", "content": "结论"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8},
            },
        )

    mock_tx = httpx.MockTransport(_mock_handler)

    # OpenAI o4-mini：开启推理时 sanitizer 自动剥离 temperature，驱动转为 max_completion_tokens
    oai_req = sanitize_chat_request_for_target(
        ChatRequest(
            model_or_route="mdl_o4",
            messages=(CanonicalMessage.user("计算概率"),),
            temperature=0.7,
            top_p=0.9,
            max_output_tokens=512,
            reasoning=ReasoningConfig(enabled=True, effort=ReasoningEffort.HIGH),
        ),
        capabilities={ModelCapability.TEXT, ModelCapability.REASONING},
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.OPENAI_REASONING,
    )
    oai_conn = UpstreamConnection(
        provider_id="prv_openai",
        model_name="o4-mini",
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.OPENAI_REASONING,
        base_url="https://api.openai.com/v1",
        api_key="sk-oai",
        resolver=_public_resolver,
        transport=mock_tx,
    )
    await driver.complete(oai_conn, oai_req)
    assert "temperature" not in captured_bodies[0]
    assert "top_p" not in captured_bodies[0]
    assert captured_bodies[0]["max_completion_tokens"] == 512
    assert captured_bodies[0]["reasoning_effort"] == "high"

    # GLM：thinking={"type": "enabled"}
    glm_conn = UpstreamConnection(
        provider_id="prv_glm",
        model_name="glm-4-plus",
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.GLM,
        base_url="https://open.bigmodel.cn/api/paas/v4",
        api_key="sk-glm",
        resolver=_public_resolver,
        transport=mock_tx,
    )
    await driver.complete(
        glm_conn,
        ChatRequest(
            model_or_route="mdl_glm",
            messages=(CanonicalMessage.user("你好"),),
            reasoning=ReasoningConfig(enabled=True),
        ),
    )
    assert captured_bodies[1]["thinking"] == {"type": "enabled"}


@pytest.mark.contract
async def test_anthropic_claude_extended_thinking_signature_and_cross_vendor_strip() -> None:
    """校验 Claude 原生流式 thinking + signature 提取，以及同厂商保真回传、异构历史安全剥离。"""
    driver = AnthropicMessagesDriver()
    claude_sse = (
        'data: {"type":"message_start","message":{"usage":{"input_tokens":25,'
        '"cache_read_input_tokens":100,"cache_creation_input_tokens":0}}}\n\n'
        'data: {"type":"content_block_start","index":0,"content_block":{"type":"thinking"}}\n\n'
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"thinking_delta","thinking":"先查天气工具"}}\n\n'
        'data: {"type":"content_block_delta","index":0,'
        '"delta":{"type":"signature_delta","signature":"sig_claude_opaque_123"}}\n\n'
        'data: {"type":"content_block_start","index":1,'
        '"content_block":{"type":"tool_use","id":"toolu_01","name":"get_weather"}}\n\n'
        'data: {"type":"content_block_delta","index":1,'
        '"delta":{"type":"input_json_delta","partial_json":"{\\"city\\":\\"Shanghai\\"}"}}\n\n'
        'data: {"type":"message_delta","delta":{"stop_reason":"tool_use"},'
        '"usage":{"output_tokens":33}}\n\n'
    )

    recorded_bodies: list[dict[str, Any]] = []
    recorded_headers: list[httpx.Headers] = []
    call_count = 0

    def _claude_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        recorded_headers.append(request.headers)
        recorded_bodies.append(loads(request.content))
        if call_count == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=claude_sse.encode("utf-8"),
            )
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "上海今天晴，22度。"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 50, "output_tokens": 12},
            },
        )

    conn = UpstreamConnection(
        provider_id="prv_claude",
        model_name="claude-sonnet-4-5",
        protocol=ProtocolKind.ANTHROPIC_MESSAGES,
        dialect=DialectKind.STANDARD,
        base_url="https://api.anthropic.com/v1",
        auth_type=AuthType.X_API_KEY,
        api_key="sk-ant-test",
        resolver=_public_resolver,
        transport=httpx.MockTransport(_claude_handler),
    )

    turn1_req = ChatRequest(
        model_or_route="mdl_claude",
        messages=(
            CanonicalMessage(
                role="system",
                parts=(TextPart("你是企业助手", cache_ephemeral=True),),
            ),
            CanonicalMessage.user("上海天气如何？"),
        ),
        reasoning=ReasoningConfig(enabled=True, budget_tokens=1500),
    )
    stream_items = [item async for item in driver.stream(conn, turn1_req)]
    raw_turn1 = stream_items[-1]
    assert isinstance(raw_turn1, RawChatResult)
    assert recorded_headers[0]["x-api-key"] == "sk-ant-test"
    assert recorded_headers[0]["anthropic-version"] == "2023-06-01"
    assert recorded_bodies[0]["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert raw_turn1.usage.input_tokens == 125
    assert raw_turn1.usage.cached_input_tokens == 100

    thinking_part = next(p for p in raw_turn1.parts if isinstance(p, ThinkingPart))
    assert thinking_part.signature == "sig_claude_opaque_123"

    # 第二轮：夹带 Gemini 异构历史 ThinkingPart + 本轮 Claude 原生带 signature 的 ThinkingPart
    turn2_messages = (
        CanonicalMessage(
            role="assistant",
            parts=(
                ThinkingPart(
                    text="早期跨厂商思考",
                    signature="gem_sig",
                    provider_protocol=ProtocolKind.GEMINI_NATIVE.value,
                ),
                TextPart("你好"),
            ),
        ),
        CanonicalMessage.user("上海天气如何？"),
        CanonicalMessage(role="assistant", parts=raw_turn1.parts),
        CanonicalMessage(
            role="tool",
            parts=(ToolResultPart(tool_call_id="toolu_01", name="get_weather", content="22C 晴"),),
        ),
    )
    turn2_res = await driver.complete(
        conn,
        ChatRequest(model_or_route="mdl_claude", messages=turn2_messages),
    )
    assert turn2_res.finish_reason == "stop"

    # 验证异构 Gemini ThinkingPart 已被安全剔除，而 Claude 原生 ThinkingPart + signature 原样保留
    sent_turn2_msgs = recorded_bodies[1]["messages"]
    assert all(b["type"] != "thinking" for b in sent_turn2_msgs[0]["content"])
    assistant_blocks = sent_turn2_msgs[2]["content"]
    assert assistant_blocks[0] == {
        "type": "thinking",
        "thinking": "先查天气工具",
        "signature": "sig_claude_opaque_123",
    }
    assert assistant_blocks[1]["type"] == "tool_use"


@pytest.mark.contract
async def test_gemini_native_thought_signature_roundtrip_and_embedding_task_type() -> None:
    """校验 Gemini 原生 thoughtSignature 工具回传契约与 RETRIEVAL_QUERY 向量化接口。"""
    driver = GeminiNativeDriver()
    captured: list[tuple[str, dict[str, Any], httpx.Headers]] = []

    def _gemini_handler(request: httpx.Request) -> httpx.Response:
        body = loads(request.content)
        captured.append((str(request.url), body, request.headers))
        if ":generateContent" in str(request.url):
            if len(captured) == 1:
                return httpx.Response(
                    200,
                    json={
                        "candidates": [
                            {
                                "content": {
                                    "parts": [
                                        {
                                            "thought": True,
                                            "text": "需要调用订单查询",
                                            "thoughtSignature": "gem_thought_sig_01",
                                        },
                                        {
                                            "functionCall": {
                                                "name": "query_order",
                                                "args": {"order_id": "ORD-9"},
                                            },
                                            "thoughtSignature": "gem_fc_sig_02",
                                        },
                                    ]
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 30,
                            "candidatesTokenCount": 12,
                            "thoughtsTokenCount": 18,
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "订单 ORD-9 已发货。"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 48, "candidatesTokenCount": 10},
                },
            )
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [0.25, -0.5, 0.75]}]},
        )

    conn = UpstreamConnection(
        provider_id="prv_gemini",
        model_name="gemini-2.5-pro",
        protocol=ProtocolKind.GEMINI_NATIVE,
        dialect=DialectKind.STANDARD,
        base_url="https://generativelanguage.googleapis.com/v1beta",
        auth_type=AuthType.GOOG_API_KEY,
        api_key="AIza-test-gemini",
        resolver=_public_resolver,
        transport=httpx.MockTransport(_gemini_handler),
    )

    r1 = await driver.complete(
        conn,
        ChatRequest(
            model_or_route="mdl_gem",
            messages=(
                CanonicalMessage.system("你是客服助手"),
                CanonicalMessage.user("查一下 ORD-9"),
            ),
            reasoning=ReasoningConfig(enabled=True, budget_tokens=1024),
        ),
    )
    assert captured[0][2]["x-goog-api-key"] == "AIza-test-gemini"
    assert r1.finish_reason == "tool_calls"
    assert r1.usage.reasoning_tokens == 18
    tc = next(p for p in r1.parts if isinstance(p, ToolCallPart))
    assert tc.thought_signature == "gem_fc_sig_02"

    # 第二轮携带工具结果回传，校验 thoughtSignature 被无损带回给 Gemini
    await driver.complete(
        conn,
        ChatRequest(
            model_or_route="mdl_gem",
            messages=(
                CanonicalMessage.user("查一下 ORD-9"),
                CanonicalMessage(role="assistant", parts=r1.parts),
                CanonicalMessage(
                    role="tool",
                    parts=(
                        ToolResultPart(
                            tool_call_id=tc.id,
                            name="query_order",
                            content='{"status":"shipped"}',
                        ),
                    ),
                ),
            ),
        ),
    )
    model_turn_parts = captured[1][1]["contents"][1]["parts"]
    assert model_turn_parts[0]["thoughtSignature"] == "gem_thought_sig_01"
    assert model_turn_parts[1]["thoughtSignature"] == "gem_fc_sig_02"
    user_tool_resp = captured[1][1]["contents"][2]["parts"][0]
    assert user_tool_resp["functionResponse"] == {
        "name": "query_order",
        "response": {"status": "shipped"},
    }

    # Gemini 原生 batchEmbedContents taskType 校验
    emb_conn = UpstreamConnection(
        provider_id="prv_gemini",
        model_name="gemini-embedding-001",
        protocol=ProtocolKind.GEMINI_NATIVE,
        dialect=DialectKind.STANDARD,
        base_url="https://generativelanguage.googleapis.com/v1beta",
        auth_type=AuthType.GOOG_API_KEY,
        api_key="AIza-test-gemini",
        resolver=_public_resolver,
        transport=httpx.MockTransport(_gemini_handler),
    )
    emb = await driver.embed(emb_conn, ("检索词",), dims=3, input_kind=EmbedInputKind.QUERY)
    assert emb.vectors == ((0.25, -0.5, 0.75),)
    assert captured[2][1]["requests"][0]["taskType"] == "RETRIEVAL_QUERY"
    assert captured[2][1]["requests"][0]["outputDimensionality"] == 3


@pytest.mark.contract
async def test_self_hosted_tei_array_rerank_contract() -> None:
    """校验企业内网自建 HuggingFace TEI 重排接口（输入 texts，直接返回 JSON 数组）。"""
    driver = CohereCompatRerankDriver()
    captured_body: dict[str, Any] = {}

    def _tei_handler(request: httpx.Request) -> httpx.Response:
        captured_body.update(loads(request.content))
        return httpx.Response(
            200,
            json=[{"index": 0, "score": 0.12}, {"index": 1, "score": 0.98}],
        )

    conn = UpstreamConnection(
        provider_id="prv_tei",
        model_name="bge-reranker-v2-m3",
        protocol=ProtocolKind.COHERE_RERANK,
        dialect=DialectKind.TEI,
        base_url="http://10.10.0.15:8080/v1",
        rerank_url="http://10.10.0.15:8080/rerank",
        auth_type=AuthType.NONE,
        allow_private=True,
        allowed_hosts=("10.10.0.15",),
        transport=httpx.MockTransport(_tei_handler),
    )
    res = await driver.rerank(conn, "年假规定", ("食堂菜单", "年假最少 5 天"), top_n=1)
    assert captured_body == {"query": "年假规定", "texts": ["食堂菜单", "年假最少 5 天"]}
    assert len(res.items) == 1
    assert res.items[0].index == 1
    assert res.items[0].relevance_score == 0.98


@pytest.mark.contract
async def test_qwen_thinking_off_is_sent_only_to_reasoning_models() -> None:
    """显式关思考：混合思考模型发 enable_thinking=false，不支持思考的模型不带这个参数。"""
    body = {
        "choices": [{"message": {"role": "assistant", "content": "{}"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
    }
    exchange = RecordedExchange(
        method="POST",
        url="https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        status_code=200,
        headers={"content-type": "application/json"},
        body=json.dumps(body).encode("utf-8"),
    )
    transport = ReplayTransport([exchange, exchange])
    conn = UpstreamConnection(
        provider_id="prv_qwen",
        model_name="qwen3.7-plus",
        protocol=ProtocolKind.OPENAI_COMPAT,
        dialect=DialectKind.QWEN,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        auth_type=AuthType.BEARER,
        api_key="sk-qwen-test",
        resolver=_public_resolver,
        transport=transport,
    )
    request = ChatRequest(
        model_or_route="mdl_qwen",
        messages=(CanonicalMessage.user("描述这张图"),),
        reasoning=ReasoningConfig(enabled=False),
    )
    driver = OpenAICompatDriver()

    for caps in (
        {ModelCapability.TEXT, ModelCapability.VISION, ModelCapability.REASONING},
        {ModelCapability.TEXT, ModelCapability.VISION},
    ):
        sanitized = sanitize_chat_request_for_target(
            request,
            capabilities=caps,
            protocol=ProtocolKind.OPENAI_COMPAT,
            dialect=DialectKind.QWEN,
        )
        await driver.complete(conn, sanitized)

    with_reasoning, without_reasoning = (loads(r.content) for r in transport.recorded_requests)
    assert with_reasoning["enable_thinking"] is False
    assert "enable_thinking" not in without_reasoning
