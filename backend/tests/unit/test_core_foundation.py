"""后端工程化核心底座单元测试（配置、分页、存储键、Redis、观测、探针、Celery、ORM 元数据）。"""

from __future__ import annotations

import json
import logging
from pathlib import PurePosixPath

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core import audit as _audit  # noqa: F401
from app.core import outbox as _outbox  # noqa: F401
from app.core.config import Settings
from app.core.database import Base
from app.core.errors import PROBLEM_MEDIA_TYPE
from app.core.logging import JsonFormatter, ReadableFormatter, request_id_var
from app.core.pagination import CursorPayload, decode_cursor, encode_cursor
from app.core.redis import RunEventStream, TokenBucketLimiter
from app.core.storage import (
    package_archive_key,
    parsed_image_key,
    parsed_markdown_key,
    raw_document_key,
    run_file_key,
    skill_workspace_key,
    skill_workspace_prefix,
    skill_workspace_seq,
)
from app.core.telemetry import GENAI_ATTR_KEYS, TelemetryManager, build_genai_span_attributes
from app.main import create_app
from tests.conftest import FakeAsyncRedis
from worker.beat_schedule import (
    BEAT_SCHEDULE,
    PURGE_RUN_FILES_HOUR_UTC,
    PURGE_RUN_FILES_MINUTE,
    PURGE_RUNS_HOUR_UTC,
    PURGE_RUNS_MINUTE,
    RUNTIME_PENDING_PATROL_SECONDS,
    RUNTIME_REAPER_INTERVAL_SECONDS,
)
from worker.celery_app import (
    QUEUE_DEFAULT,
    QUEUE_INGEST_EMBED,
    QUEUE_INGEST_OCR,
    QUEUE_INGEST_PARSE,
    QUEUE_RUNTIME,
    create_celery_app,
)


@pytest.mark.unit
def test_prod_settings_forbids_unsafe_defaults() -> None:
    strong_master = "ProdMasterKey!9xQz#72LpWmK4nR8vT1zB5c"
    strong_session = "ProdSessionKey@6vHy$38NqJdF9pM2wX4kG7t"

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="prod",
            database_url="postgresql+psycopg://u:p@db:5432/ap",
            redis_url="redis://redis:6379/0",
            encryption_master_key=strong_master,  # type: ignore[arg-type]
            session_secret_key=strong_session,  # type: ignore[arg-type]
            allow_private_egress_in_dev=True,
        )

    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="prod",
            database_url="postgresql+psycopg://u:p@db:5432/ap",
            redis_url="redis://redis:6379/0",
            encryption_master_key=strong_master,  # type: ignore[arg-type]
            session_secret_key=strong_session,  # type: ignore[arg-type]
            s3_access_key="minioadmin",
            s3_secret_key="minioadmin",  # type: ignore[arg-type]
        )

    # 生产环境禁止 .env.example 中的占位密钥与低熵重复密钥
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="prod",
            database_url="postgresql+psycopg://u:p@db:5432/ap",
            redis_url="redis://redis:6379/0",
            encryption_master_key="dev-only-replace-with-32-plus-char-random-master-key",  # type: ignore[arg-type]
            session_secret_key=strong_session,  # type: ignore[arg-type]
        )

    # 生产环境的会话 Cookie 必须只走 HTTPS
    with pytest.raises(ValidationError, match="Secure"):
        Settings(
            _env_file=None,  # type: ignore[call-arg]
            app_env="prod",
            database_url="postgresql+psycopg://u:p@db:5432/ap",
            redis_url="redis://redis:6379/0",
            encryption_master_key=strong_master,  # type: ignore[arg-type]
            session_secret_key=strong_session,  # type: ignore[arg-type]
            session_cookie_secure=False,
        )


def _exposed_settings(**overrides: object) -> Settings:
    """staging 配置：密钥足够强，代理信任与跨域来源按需覆盖。"""
    values: dict[str, object] = {
        "app_env": "staging",
        "database_url": "postgresql+psycopg://u:p@db:5432/ap",
        "redis_url": "redis://redis:6379/0",
        "encryption_master_key": "StageMasterKey!9xQz#72LpWmK4nR8vT1zB5c",
        "session_secret_key": "StageSessionKey@6vHy$38NqJdF9pM2wX4kG7t",
        "forwarded_allow_ips": "172.28.0.0/24",
        "cors_allow_origins": "https://admin.example.com,https://portal.example.com",
        "egress_proxy_url": "http://smokescreen:4750",
        "executor_base_url": "https://executor.internal:8443",
        "executor_client_cert": "/etc/agent-platform/executor/client.crt",
        "executor_client_key": "/etc/agent-platform/executor/client.key",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]


@pytest.mark.unit
def test_exposed_envs_require_egress_proxy() -> None:
    """staging/prod 只经出口代理出网（toolhub-v1.md 5.1），dev 可以不配。"""
    assert _exposed_settings().egress_proxy_url == "http://smokescreen:4750"
    for env in ("staging", "prod"):
        for missing in (None, "", "  "):
            with pytest.raises(ValidationError, match="EGRESS_PROXY_URL"):
                _exposed_settings(app_env=env, egress_proxy_url=missing)
    assert _exposed_settings(app_env="dev", egress_proxy_url="").egress_proxy_url is None
    secret = "s3cret-proxy-pass"
    for bad in ("smokescreen:4750", "socks5://smokescreen:4750", "http://", "http://h:99999"):
        with pytest.raises(ValidationError, match="EGRESS_PROXY_URL"):
            _exposed_settings(app_env="dev", egress_proxy_url=bad)
    # 报错文字里不带原值（pydantic 自己附的 input_value 不归这里管）
    with pytest.raises(ValidationError) as exc_info:
        _exposed_settings(egress_proxy_url=f"ftp://u:{secret}@proxy:1")
    assert secret not in str([error["msg"] for error in exc_info.value.errors()])


@pytest.mark.unit
def test_exposed_envs_require_executor_https_and_client_cert() -> None:
    """平台直连 executor（executor-v1.md 8.1）：staging/prod 只走 https 加 mTLS，dev 可以 http。"""
    staging = _exposed_settings()
    assert staging.executor_base_url == "https://executor.internal:8443"
    assert staging.executor_connect_timeout_ms == 2000
    for env in ("staging", "prod"):
        with pytest.raises(ValidationError, match="EXECUTOR_BASE_URL 必须是 https"):
            _exposed_settings(app_env=env, executor_base_url="http://executor.internal:8001")
        with pytest.raises(ValidationError, match="EXECUTOR_CLIENT_CERT"):
            _exposed_settings(app_env=env, executor_client_cert="", executor_client_key=" ")
    with pytest.raises(ValidationError, match="要一起配"):
        _exposed_settings(executor_client_key=None)
    with pytest.raises(ValidationError, match="要一起配"):
        _exposed_settings(app_env="dev", executor_client_cert=None)
    dev = _exposed_settings(
        app_env="dev",
        executor_base_url="http://localhost:8001",
        executor_client_cert="",
        executor_client_key="",
        executor_ca_bundle="",
    )
    assert (dev.executor_client_cert, dev.executor_client_key, dev.executor_ca_bundle) == (
        None,
        None,
        None,
    )


@pytest.mark.unit
def test_executor_base_url_shape_is_checked_without_echoing_it() -> None:
    secret = "s3cret-executor-pass"
    for bad in (
        "executor.internal:8443",
        "ftp://executor.internal",
        "https://",
        "https://executor.internal:99999",
        "https://executor.internal:8443/v1",
        "https://executor.internal:8443?x=1",
        f"https://u:{secret}@executor.internal:8443",
    ):
        with pytest.raises(ValidationError, match="EXECUTOR_BASE_URL") as exc_info:
            _exposed_settings(app_env="dev", executor_base_url=bad)
        assert secret not in str([error["msg"] for error in exc_info.value.errors()])
    assert _exposed_settings(executor_base_url="https://10.0.8.2:8443/").executor_base_url
    for bad_timeout in (0, 99, 60001):
        with pytest.raises(ValidationError, match="executor_connect_timeout_ms"):
            _exposed_settings(executor_connect_timeout_ms=bad_timeout)


@pytest.mark.unit
def test_toolhub_settings_defaults_and_cross_checks(test_settings: Settings) -> None:
    assert test_settings.toolhub_private_cidr_list() == []
    assert test_settings.toolhub_allowed_port_set() == frozenset({443})
    assert (
        test_settings.toolhub_sync_min_interval_seconds,
        test_settings.toolhub_sync_default_interval_seconds,
        test_settings.toolhub_sync_max_interval_seconds,
    ) == (1800, 3600, 86400)
    assert test_settings.toolhub_ca_bundle is None

    settings = _exposed_settings(
        toolhub_private_cidrs="10.20.0.0/16, 192.168.1.0/24,100.64.0.0/10,fd00::/8",
        toolhub_allowed_ports="443, 8443,443",
    )
    assert [str(net) for net in settings.toolhub_private_cidr_list()] == [
        "10.20.0.0/16",
        "192.168.1.0/24",
        "100.64.0.0/10",
        "fd00::/8",
    ]
    assert settings.toolhub_allowed_port_set() == frozenset({443, 8443})


@pytest.mark.unit
@pytest.mark.parametrize(
    "cidrs",
    [
        "0.0.0.0/0",
        "10.0.0.0/7",
        "8.8.8.0/24",
        "127.0.0.0/8",
        "0.0.0.0/8",
        "169.254.169.254/32",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::1/128",
        "fe80::/10",
        "::ffff:10.0.0.0/104",
        "10.0.0.0/8,not-a-cidr",
    ],
)
def test_toolhub_private_cidrs_only_private_networks(cidrs: str) -> None:
    with pytest.raises(ValidationError, match="TOOLHUB_PRIVATE_CIDRS"):
        _exposed_settings(toolhub_private_cidrs=cidrs)


@pytest.mark.unit
def test_toolhub_ports_and_intervals_rejected() -> None:
    for ports in ("", " , ", "0", "65536", "443,abc", "-1", "４４３"):
        with pytest.raises(ValidationError, match="TOOLHUB_ALLOWED_PORTS"):
            _exposed_settings(toolhub_allowed_ports=ports)
    with pytest.raises(ValidationError, match="TOOLHUB_SYNC_DEFAULT_INTERVAL_SECONDS"):
        _exposed_settings(toolhub_sync_min_interval_seconds=7200)
    with pytest.raises(ValidationError, match="TOOLHUB_SYNC_DEFAULT_INTERVAL_SECONDS"):
        _exposed_settings(toolhub_sync_max_interval_seconds=600)
    with pytest.raises(ValidationError, match="TOOLHUB_MCP_MAX_SSE_EVENT_BYTES"):
        _exposed_settings(toolhub_mcp_max_sse_event_bytes=16 * 1024 * 1024)
    with pytest.raises(ValidationError, match="toolhub_sync_jitter_ratio"):
        _exposed_settings(toolhub_sync_jitter_ratio=0.6)


@pytest.mark.unit
def test_exposed_envs_require_explicit_proxy_trust_and_https_origins() -> None:
    assert _exposed_settings().forwarded_allow_ips == "172.28.0.0/24"
    for trusted in (None, "", " , ", "*", "172.28.0.0/24,*"):
        with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS"):
            _exposed_settings(forwarded_allow_ips=trusted)
    for origins in ("*", "null", "http://admin.example.com", "https://a.example.com,*"):
        with pytest.raises(ValidationError, match="CORS_ALLOW_ORIGINS"):
            _exposed_settings(cors_allow_origins=origins)


@pytest.mark.unit
def test_dev_env_keeps_local_defaults_for_proxy_and_origins() -> None:
    dev = _exposed_settings(
        app_env="dev", forwarded_allow_ips=None, cors_allow_origins="http://localhost:5173"
    )
    assert dev.forwarded_allow_ips is None
    assert dev.cors_origin_list() == ["http://localhost:5173"]


@pytest.mark.unit
def test_cursor_pagination_roundtrip_and_invalid_rejected() -> None:
    payload = CursorPayload(sort_value="2026-12-19T10:00:00Z", id="doc_123")
    token = encode_cursor(payload)
    assert decode_cursor(token) == payload

    with pytest.raises(Exception) as exc_info:
        decode_cursor("not-valid-base64-json!!!")
    assert getattr(exc_info.value, "code", None) == "INVALID_CURSOR"


@pytest.mark.unit
def test_storage_key_layout_and_traversal_defense() -> None:
    assert raw_document_key("kb_1", "doc_2", "manual.pdf") == "raw/kb_1/doc_2/manual.pdf"
    assert raw_document_key("kb_1", "doc_2", "../../evil.pdf") == "raw/kb_1/doc_2/evil.pdf"
    assert parsed_markdown_key("doc_2") == "parsed/doc_2/content.md"
    assert parsed_image_key("doc_2", 3) == "parsed/doc_2/images/3.png"
    assert (
        package_archive_key("com.example/douyin-publisher", "1.2.0")
        == "packages/com.example/douyin-publisher/1.2.0.agentpkg"
    )

    with pytest.raises(ValueError):
        raw_document_key("../escape", "doc_2", "a.txt")
    with pytest.raises(ValueError):
        package_archive_key("a/b/c", "1.0.0")


@pytest.mark.unit
def test_snapshots_of_a_session_never_share_a_key() -> None:
    """序号一样的两份，键也不一样；从键里认得出序号，别的键认不出来。"""
    first = skill_workspace_key("run_1", "step_1-1", 12, "a1b2")
    second = skill_workspace_key("run_1", "step_1-1", 12, "c3d4")

    assert first == "runs/run_1/skills/step_1-1/12-a1b2.tar.gz"
    assert first != second
    assert first.startswith(skill_workspace_prefix("run_1", "step_1-1"))
    assert [skill_workspace_seq(key) for key in (first, second)] == [12, 12]
    assert skill_workspace_seq(run_file_key("run_1", "rf_1")) is None
    with pytest.raises(ValueError):
        skill_workspace_key("run_1", "step_1-1", 1, "../x")
    with pytest.raises(ValueError):
        skill_workspace_key("run_1", "step_1-1", 0, "a1b2")


@pytest.mark.unit
async def test_token_bucket_limiter_and_sse_stream(fake_redis: FakeAsyncRedis) -> None:
    limiter = TokenBucketLimiter(fake_redis)
    d1 = await limiter.consume("qwen", capacity=2, refill_rate_per_sec=1.0, now_ms=1000)
    d2 = await limiter.consume("qwen", capacity=2, refill_rate_per_sec=1.0, now_ms=1000)
    d3 = await limiter.consume("qwen", capacity=2, refill_rate_per_sec=1.0, now_ms=1000)
    assert d1.allowed is True and d1.remaining == 1
    assert d2.allowed is True and d2.remaining == 0
    assert d3.allowed is False and d3.retry_after_seconds >= 1.0

    # 1 秒后补充 1 个令牌，再次放行
    d4 = await limiter.consume("qwen", capacity=2, refill_rate_per_sec=1.0, now_ms=2000)
    assert d4.allowed is True

    stream = RunEventStream(fake_redis, maxlen=100, default_ttl_seconds=600)
    id1 = await stream.publish("run_1", "run.start", {"version": 1})
    id2 = await stream.publish("run_1", "delta", {"text": "你好"})
    await stream.expire_stream("run_1")

    resumed = await stream.read("run_1", last_event_id=id1)
    assert len(resumed) == 1
    assert resumed[0].event_id == id2
    assert resumed[0].event_type == "delta"
    assert resumed[0].data["text"] == "你好"

    assert await stream.is_cancelled("run_1") is False
    await stream.request_cancel("run_1")
    assert await stream.is_cancelled("run_1") is True


@pytest.mark.unit
def test_probes_middleware_unhandled_error_and_metrics(test_settings: Settings) -> None:
    async def ok_check() -> dict[str, str]:
        return {"status": "ok"}

    async def fail_check() -> dict[str, str]:
        raise RuntimeError("redis connection refused")

    app_ok = create_app(
        settings=test_settings,
        validate_settings_on_startup=False,
        readiness_checks={"postgres": ok_check, "redis": ok_check},
    )

    @app_ok.get("/_test/boom")
    async def _boom() -> None:
        raise RuntimeError("database password leaked internally")

    with TestClient(app_ok, raise_server_exceptions=False) as client:
        live = client.get("/livez", headers={"X-Request-ID": "req-custom-001"})
        assert live.status_code == 200
        assert live.headers["x-request-id"] == "req-custom-001"
        assert live.headers["x-content-type-options"] == "nosniff"
        assert live.headers["x-frame-options"] == "DENY"

        # 含换行/空格等非法字符的 X-Request-ID 必须被替换为全新安全 UUID，防日志注入
        bad_req = client.get("/livez", headers={"X-Request-ID": "bad-id;injected"})
        assert bad_req.headers["x-request-id"] != "bad-id;injected"

        ready = client.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"

        boom = client.get("/_test/boom", headers={"X-Request-ID": "req-err-500"})
        assert boom.status_code == 500
        assert boom.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
        body = boom.json()
        assert body["code"] == "INTERNAL_SERVER_ERROR"
        assert body["request_id"] == "req-err-500"
        assert "password" not in body["detail"]

        # 未匹配路由归类为 __unmatched__，防止高基数路径爆炸
        not_found = client.get("/nonexistent-path-99999")
        assert not_found.status_code == 404

        metrics_resp = client.get("/metrics")
        assert metrics_resp.status_code == 200
        assert "ap_http_requests_total" in metrics_resp.text
        assert 'path="__unmatched__"' in metrics_resp.text
        assert "/nonexistent-path-99999" not in metrics_resp.text

    app_degraded = create_app(
        settings=test_settings,
        validate_settings_on_startup=False,
        readiness_checks={"postgres": ok_check, "redis": fail_check},
    )
    with TestClient(app_degraded) as client:
        resp = client.get("/readyz")
        assert resp.status_code == 503
        assert resp.json()["status"] == "not_ready"
        assert resp.json()["checks"]["redis"] == {"status": "error"}


@pytest.mark.unit
def test_create_app_without_settings_enables_dynamic_cors_and_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证生产无参入口 create_app() 同样激活 CORS、动态 Telemetry 与模板化路径标签。"""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/ap")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("ENCRYPTION_MASTER_KEY", "DevTestMasterKey!9876543210ABCDEF")
    monkeypatch.setenv("SESSION_SECRET_KEY", "DevTestSessionKey@1234567890XYZABC")
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://admin.example.com")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        prod_style_app = create_app()
        with TestClient(prod_style_app) as client:
            preflight = client.options(
                "/healthz",
                headers={
                    "Origin": "https://admin.example.com",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert preflight.status_code == 200
            assert (
                preflight.headers.get("access-control-allow-origin") == "https://admin.example.com"
            )
            client.get("/healthz")
            metrics_resp = client.get("/metrics")
            assert metrics_resp.status_code == 200
            assert 'ap_http_requests_total{method="GET",path="/healthz",status="200"}' in (
                metrics_resp.text
            )
    finally:
        get_settings.cache_clear()


def _failed_download(logger: str) -> logging.LogRecord:
    extra = {
        "object_key": "packages/com.example/echo",
        "cause": "key test-secret-value-01",
        "attempts": 2,
        "versions": ["1.0.0", PurePosixPath("1.1.0")],
    }
    return logging.getLogger(logger).makeRecord(
        logger, logging.WARNING, "x.py", 1, "download_failed", (), None, extra=extra
    )


@pytest.mark.unit
def test_logs_show_the_extra_fields_of_our_own_code() -> None:
    """对象键、原因这些写在 extra 里，不输出就查不了问题；值也要脱敏。"""
    secrets = ["test-secret-value-01"]
    record = _failed_download("app.toolhub.packages.archives")
    parsed = json.loads(JsonFormatter(known_secrets=secrets).format(record))
    assert (parsed["message"], parsed["attempts"]) == ("download_failed", 2)
    assert parsed["object_key"] == "packages/com.example/echo"
    assert parsed["cause"] == "key ***REDACTED***"
    assert parsed["versions"] == ["1.0.0", "1.1.0"]
    line = ReadableFormatter(known_secrets=secrets).format(record)
    assert "download_failed object_key=packages/com.example/echo cause=key ***REDACTED***" in line


@pytest.mark.unit
def test_logs_leave_out_the_extra_fields_of_libraries() -> None:
    """Celery 放在 extra 里的是任务的参数和返回值。"""
    record = _failed_download("celery.app.trace")
    assert "object_key" not in json.loads(JsonFormatter().format(record))
    assert "object_key" not in ReadableFormatter().format(record)


@pytest.mark.unit
def test_logging_context_redaction_and_telemetry_genai_mapping(test_settings: Settings) -> None:
    token = request_id_var.set("req-log-42")
    try:
        formatter = JsonFormatter(known_secrets=["sk-super-secret-value-999"])
        rec = logging.LogRecord(
            "app.test",
            logging.INFO,
            "test.py",
            1,
            "provider failed with key sk-super-secret-value-999",
            (),
            None,
        )
        parsed = json.loads(formatter.format(rec))
    finally:
        request_id_var.reset(token)

    assert parsed["request_id"] == "req-log-42"
    assert "sk-super-secret-value-999" not in parsed["message"]
    assert "***REDACTED***" in parsed["message"]

    attrs = build_genai_span_attributes(
        provider="dashscope",
        request_model="qwen-max",
        input_tokens=120,
        output_tokens=80,
        agent_id="agt_1",
        run_id="run_1",
    )
    assert attrs[GENAI_ATTR_KEYS["system"]] == "dashscope"
    assert attrs[GENAI_ATTR_KEYS["input_tokens"]] == 120
    assert attrs[GENAI_ATTR_KEYS["run_id"]] == "run_1"

    tm = TelemetryManager(test_settings)
    tm.llm_tokens_total.labels(provider="dashscope", model="qwen-max", direction="input").inc(120)
    raw, content_type = tm.render_prometheus_metrics()
    assert b"ap_llm_tokens_total" in raw
    assert "text/plain" in content_type


@pytest.mark.unit
def test_celery_queues_and_core_tables_registered(test_settings: Settings) -> None:
    from app.core.database import DatabaseManager
    from app.core.redis import RedisManager

    celery = create_celery_app(broker_url="redis://localhost:6379/1", max_tasks_per_child=150)
    queue_names = {q.name for q in celery.conf.task_queues}
    assert queue_names == {
        QUEUE_DEFAULT,
        QUEUE_INGEST_PARSE,
        QUEUE_INGEST_EMBED,
        QUEUE_INGEST_OCR,
        QUEUE_RUNTIME,
    }
    assert celery.conf.accept_content == ["json"]
    assert celery.conf.task_serializer == "json"
    assert celery.conf.task_acks_late is True
    assert celery.conf.task_reject_on_worker_lost is True
    assert celery.conf.worker_prefetch_multiplier == 1
    assert celery.conf.worker_max_tasks_per_child == 150
    assert celery.conf.task_soft_time_limit == 300
    assert celery.conf.task_time_limit == 360
    assert "toolhub-store-sync" in celery.conf.beat_schedule

    # Beat 调度表声明的全部任务必须在 Celery 任务注册表中真实存在（防 unregistered task 错误）
    celery.loader.import_default_modules()
    for mod in celery.conf.include:
        __import__(mod)
    for entry in celery.conf.beat_schedule.values():
        assert entry["task"] in celery.tasks, f"Beat task missing: {entry['task']}"

    # DB / Redis 连接池超时参数与幂等进行中 TTL 基线校验
    db_mgr = DatabaseManager(test_settings)
    redis_mgr = RedisManager(test_settings)
    assert redis_mgr.idempotency._in_progress_ttl >= 300
    assert redis_mgr._pool.connection_kwargs["socket_timeout"] == 5.0
    assert redis_mgr._pool.connection_kwargs["socket_connect_timeout"] == 5.0
    assert db_mgr.engine is not None

    assert "audit_log" in Base.metadata.tables
    assert "outbox" in Base.metadata.tables


@pytest.mark.unit
def test_runtime_queue_routes_and_schedules() -> None:
    """执行、恢复运行进 runtime 队列；心跳巡检、待处理项巡检、清理都走 default。"""
    celery = create_celery_app(broker_url="redis://localhost:6379/1")
    router = celery.amqp.router
    for name in ("app.runtime.tasks.execute_run", "app.runtime.tasks.resume_run"):
        assert router.route({}, name)["queue"].name == QUEUE_RUNTIME
    patrols = (
        "app.runtime.tasks.reap_stale_runs",
        "app.runtime.tasks.expire_pending_items",
        "app.runtime.tasks.purge_runs",
        "app.runtime.tasks.purge_run_files",
    )
    for name in patrols:
        assert router.route({}, name)["queue"].name == QUEUE_DEFAULT
    # worker 不带 -Q 时消费的队列里有 runtime
    assert QUEUE_RUNTIME in celery.amqp.queues.consume_from

    reaper = BEAT_SCHEDULE["runtime-heartbeat-reaper"]
    assert reaper["task"] == "app.runtime.tasks.reap_stale_runs"
    assert reaper["schedule"].total_seconds() == RUNTIME_REAPER_INTERVAL_SECONDS
    expire = BEAT_SCHEDULE["runtime-expire-pending-items"]
    assert expire["task"] == "app.runtime.tasks.expire_pending_items"
    assert expire["schedule"].total_seconds() == RUNTIME_PENDING_PATROL_SECONDS
    assert expire["options"] == {"queue": QUEUE_DEFAULT}
    runs_at = (PURGE_RUNS_HOUR_UTC, PURGE_RUNS_MINUTE)
    files_at = (PURGE_RUN_FILES_HOUR_UTC, PURGE_RUN_FILES_MINUTE)
    for name, at in (("purge-runs", runs_at), ("purge-run-files", files_at)):
        purge = BEAT_SCHEDULE[f"runtime-{name}"]
        assert purge["task"] == f"app.runtime.tasks.{name.replace('-', '_')}"
        assert purge["options"] == {"queue": QUEUE_DEFAULT}
        daily = purge["schedule"]
        assert (daily.hour, daily.minute) == ({at[0]}, {at[1]})
        assert daily.day_of_week == set(range(7))
        assert daily.day_of_month == set(range(1, 32))
        assert daily.month_of_year == set(range(1, 13))
    # 先删运行，再清它们留下的文件
    assert runs_at < files_at


@pytest.mark.unit
def test_runtime_settings_defaults_and_cross_checks(test_settings: Settings) -> None:
    assert test_settings.runtime_max_parallel_nodes == 4
    assert (
        test_settings.runtime_chat_max_node_executions,
        test_settings.runtime_task_max_node_executions,
    ) == (100, 500)
    assert (
        test_settings.runtime_chat_timeout_seconds,
        test_settings.runtime_task_timeout_seconds,
    ) == (300, 1200)
    assert (
        test_settings.runtime_chat_max_run_tokens,
        test_settings.runtime_task_max_run_tokens,
    ) == (200_000, 1_000_000)
    assert (
        test_settings.runtime_heartbeat_interval_seconds,
        test_settings.runtime_heartbeat_timeout_seconds,
    ) == (10, 30)
    # M2.1 验收：杀掉 api 进程后 60 秒内运行被标为中断（最晚是心跳超时再加一个巡检间隔）
    assert test_settings.runtime_heartbeat_timeout_seconds + RUNTIME_REAPER_INTERVAL_SECONDS <= 60
    assert test_settings.runtime_debug_concurrency_per_user == 3
    assert test_settings.runtime_run_retention_days == 30
    assert test_settings.runtime_debug_runs_kept_per_agent == 200
    assert (
        test_settings.runtime_pending_timeout_minutes,
        test_settings.runtime_pending_timeout_max_minutes,
    ) == (30, 10080)
    assert test_settings.runtime_step_io_max_bytes == 65536

    with pytest.raises(ValidationError, match="RUNTIME_HEARTBEAT_TIMEOUT_SECONDS"):
        _exposed_settings(
            runtime_heartbeat_interval_seconds=30, runtime_heartbeat_timeout_seconds=30
        )
    with pytest.raises(ValidationError, match="RUNTIME_PENDING_TIMEOUT_MINUTES"):
        _exposed_settings(
            runtime_pending_timeout_minutes=120, runtime_pending_timeout_max_minutes=60
        )
    with pytest.raises(ValidationError, match="runtime_max_parallel_nodes"):
        _exposed_settings(runtime_max_parallel_nodes=0)


@pytest.mark.unit
def test_validation_error_does_not_echo_sensitive_input() -> None:
    """验证 P2 脱敏修复：参数校验失败响应不得回显客户端传入的敏感明文值。"""
    from pydantic import BaseModel, Field

    app = create_app(validate_settings_on_startup=False)

    class _ItemIn(BaseModel):
        api_key: str = Field(min_length=20)

    @app.post("/_test/validate")
    async def _validate_endpoint(payload: _ItemIn) -> dict[str, str]:
        return {"ok": payload.api_key}

    with TestClient(app) as client:
        resp = client.post("/_test/validate", json={"api_key": "short-secret-leak"})
    assert resp.status_code == 422
    assert "short-secret-leak" not in resp.text
