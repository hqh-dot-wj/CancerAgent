"""百度文档解析的密钥防泄露：令牌、AK、SK、结果签名不进异常文本、异常链、冷却记录、日志与句柄；
令牌缓存跨实例共享且在 Redis 里加密，被判失效时只清掉那一份。"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import traceback
from typing import Any

import httpx
import pytest

from app.core.cache import CacheClient
from app.model_hub.adapters import OAuth2TokenCache
from app.model_hub.adapters.baidu_aip_auth import (
    AipTokenOptions,
    QuerySecretLogFilter,
    acquire_baidu_aip_token,
    discard_baidu_aip_token,
    install_query_secret_log_filter,
    scrub_query_secrets,
)
from app.model_hub.domain import DocumentParseJobRequest, ModelGatewayError
from tests.conftest import FakeAsyncRedis
from tests.helpers.model_hub_doc_jobs_baidu import (
    API_KEY,
    CREDENTIAL_JSON,
    PADDLE,
    PDF_BYTES,
    SECRET_KEY,
    TOKEN,
    TOKEN_2,
    BaiduEnv,
    ScriptedBaidu,
    _public_resolver,
    assert_no_secrets,
    build_baidu_env,
    error_body,
    new_cipher,
    reply,
    submit_body,
    success_query_body,
    token_body,
)

pytestmark = pytest.mark.security


def _request(env: BaiduEnv) -> DocumentParseJobRequest:
    return DocumentParseJobRequest(
        model_or_route=env.model_ids[PADDLE], file_bytes=PDF_BYTES, filename="a.pdf"
    )


def _exception_texts(exc: BaseException) -> list[str]:
    texts = ["".join(traceback.format_exception(exc))]
    current: BaseException | None = exc
    while current is not None:
        texts.append(str(current))
        if isinstance(current, ModelGatewayError):
            texts.extend([current.detail or "", current.upstream_detail or ""])
        current = current.__cause__ or current.__context__
    return texts


def _capture_cooldowns(env: BaiduEnv, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []
    original = env.store.mark_credential_cooldown

    async def _capture(credential_id: str, **kwargs: Any) -> None:
        messages.append(str(kwargs["error_message"]))
        await original(credential_id, **kwargs)

    monkeypatch.setattr(env.store, "mark_credential_cooldown", _capture)
    return messages


async def test_rejected_token_twice_raises_without_leaking(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    fake = ScriptedBaidu(tokens=[TOKEN, TOKEN_2])
    fake.queue(
        PADDLE,
        "submit",
        reply(error_body(110, f"Access token invalid: {TOKEN}")),
        reply(error_body(111, "Access token expired")),
    )
    env = await build_baidu_env(httpx.MockTransport(fake))
    cooldowns = _capture_cooldowns(env, monkeypatch)

    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env))
    assert exc_info.value.code == "MODEL_AUTH_INVALID"
    assert len(fake.calls("token")) == 2
    assert cooldowns, "凭据应进入冷却"
    assert_no_secrets(*_exception_texts(exc_info.value), *cooldowns, caplog.text)


async def test_transport_error_chain_is_cut(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    def _refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", _refuse)
    env = await build_baidu_env(httpx.MockTransport(fake))

    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env))
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__suppress_context__ is True
    assert_no_secrets(*_exception_texts(exc_info.value), caplog.text)


async def test_error_body_echoing_url_is_scrubbed(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    echoed = f"bad gateway for /task?access_token={TOKEN}&x=1"
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", lambda _r: httpx.Response(502, text=echoed))
    env = await build_baidu_env(httpx.MockTransport(fake))

    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env))
    assert "access_token=" in (exc_info.value.upstream_detail or "")
    assert_no_secrets(*_exception_texts(exc_info.value), caplog.text)


async def test_httpx_request_logs_are_scrubbed(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="httpx")
    fake = ScriptedBaidu()
    fake.queue(PADDLE, "submit", reply(submit_body()))
    fake.queue(PADDLE, "query", reply(success_query_body()))
    env = await build_baidu_env(httpx.MockTransport(fake))

    handle = await env.svc.submit_document_parse_job(_request(env))
    done = await env.svc.poll_document_parse_job(handle)
    assert done.blocks
    messages = [r.getMessage() for r in caplog.records if r.name == "httpx"]
    assert any("access_token=***" in m for m in messages)
    assert any("authorization=***" in m for m in messages)
    assert_no_secrets(caplog.text, *messages, str(done.handle.dump()))


async def test_token_exchange_failure_does_not_echo_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        detail = f"unknown client id {API_KEY} / {SECRET_KEY}"
        return httpx.Response(401, json={"error": "invalid_client", "error_description": detail})

    env = await build_baidu_env(httpx.MockTransport(_handler))
    cooldowns = _capture_cooldowns(env, monkeypatch)
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env))
    assert exc_info.value.code == "MODEL_AUTH_INVALID"
    assert "invalid_client" in str(exc_info.value)
    assert_no_secrets(*_exception_texts(exc_info.value), *cooldowns)


async def test_token_exchange_transport_error_is_gateway_error() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    env = await build_baidu_env(httpx.MockTransport(_handler))
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env))
    assert exc_info.value.code == "MODEL_UPSTREAM_UNAVAILABLE"
    assert_no_secrets(*_exception_texts(exc_info.value))


async def test_malformed_credential_is_not_echoed() -> None:
    fake = ScriptedBaidu()
    env = await build_baidu_env(httpx.MockTransport(fake))
    raw = "not-json-but-a-secret-value-123456"
    provider = await env.store.get_provider(env.provider_ids[0])
    assert provider is not None
    cred = provider.credentials[0]
    sealed = new_cipher().encrypt(raw, aad=f"provider_credential:{cred.id}")
    env.store.providers[provider.id] = dataclasses.replace(
        provider, credentials=(dataclasses.replace(cred, secret_enc=sealed),)
    )
    with pytest.raises(ModelGatewayError) as exc_info:
        await env.svc.submit_document_parse_job(_request(env))
    assert exc_info.value.code == "MODEL_AUTH_INVALID"
    assert all(raw not in text for text in _exception_texts(exc_info.value))
    assert fake.requests == []


def _token_transport(counter: list[str]) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        token = TOKEN if not counter else TOKEN_2
        counter.append(token)
        return httpx.Response(200, json=token_body(token))

    return httpx.MockTransport(_handler)


async def test_token_cache_is_encrypted_shared_and_discarded_precisely() -> None:
    redis = FakeAsyncRedis()
    shared = CacheClient(redis, namespace="oauth")
    issued: list[str] = []
    options = AipTokenOptions(resolver=_public_resolver, transport=_token_transport(issued))
    cache_a = OAuth2TokenCache(cache=shared, cipher=new_cipher())
    cache_b = OAuth2TokenCache(cache=shared, cipher=new_cipher())

    assert await acquire_baidu_aip_token(cache_a, CREDENTIAL_JSON, options) == TOKEN
    # 另一实例命中 Redis，不再换令牌；Redis 里存的是密文
    assert await acquire_baidu_aip_token(cache_b, CREDENTIAL_JSON, options) == TOKEN
    assert issued == [TOKEN]
    stored = list(redis._kv.values())
    assert stored
    assert_no_secrets(*stored)

    # 拿着旧令牌来清缓存不会误删别人刚换的新令牌
    await discard_baidu_aip_token(cache_a, CREDENTIAL_JSON, "24.some-other-token", options)
    assert await acquire_baidu_aip_token(cache_b, CREDENTIAL_JSON, options) == TOKEN
    assert issued == [TOKEN]

    await discard_baidu_aip_token(cache_a, CREDENTIAL_JSON, TOKEN, options)
    assert await acquire_baidu_aip_token(cache_a, CREDENTIAL_JSON, options) == TOKEN_2
    assert issued == [TOKEN, TOKEN_2]
    # 实例 B 本地仍缓存旧令牌，被上游判失效时同样走 discard 后拿到新令牌
    await discard_baidu_aip_token(cache_b, CREDENTIAL_JSON, TOKEN, options)
    assert await acquire_baidu_aip_token(cache_b, CREDENTIAL_JSON, options) == TOKEN_2
    assert issued == [TOKEN, TOKEN_2]


async def test_concurrent_acquire_exchanges_once() -> None:
    issued: list[str] = []
    options = AipTokenOptions(resolver=_public_resolver, transport=_token_transport(issued))
    cache = OAuth2TokenCache()
    tokens = await asyncio.gather(
        *(acquire_baidu_aip_token(cache, CREDENTIAL_JSON, options) for _ in range(5))
    )
    assert set(tokens) == {TOKEN}
    assert issued == [TOKEN]


def test_scrub_and_log_filter_are_idempotent() -> None:
    text = f"POST https://h/x?access_token={TOKEN}&client_id={API_KEY}&Authorization=abc"
    scrubbed = scrub_query_secrets(text)
    assert scrubbed == "POST https://h/x?access_token=***&client_id=***&Authorization=***"
    assert scrub_query_secrets("no secrets here") == "no secrets here"

    install_query_secret_log_filter()
    install_query_secret_log_filter()
    filters = [f for f in logging.getLogger("httpx").filters if isinstance(f, QuerySecretLogFilter)]
    assert len(filters) == 1

    record = logging.LogRecord("httpx", logging.INFO, __file__, 1, "%s %d", (text, 200), None)
    assert filters[0].filter(record) is True
    assert record.getMessage() == f"{scrubbed} 200"
