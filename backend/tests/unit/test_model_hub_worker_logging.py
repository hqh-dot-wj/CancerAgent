"""worker 日志：接管 Celery 的日志初始化后，httpx、httpcore 不再打 INFO。

httpx 的 INFO 日志带完整请求 URL，百度 AIP 等接口把 access_token 放在查询串里。
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from celery.signals import setup_logging

from app.core.config import Settings
from app.core.logging import ReadableFormatter
from worker import celery_app as celery_module

pytestmark = pytest.mark.unit

TOKEN = "24.6c5e1ff107f0e8bcef8c46d3424a0e78.2592000.1769904000.282335-118000001"


@pytest.fixture
def restore_logging() -> Iterator[None]:
    names = ("", *celery_module.QUIET_HTTP_LOGGERS)
    saved = {name: logging.getLogger(name) for name in names}
    state = {name: (lg.level, list(lg.handlers)) for name, lg in saved.items()}
    try:
        yield
    finally:
        for name, (level, handlers) in state.items():
            saved[name].setLevel(level)
            saved[name].handlers = handlers


def test_setup_logging_signal_quiets_http_client_logs(
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    restore_logging: None,
) -> None:
    _ = restore_logging
    monkeypatch.setattr(celery_module, "get_settings", lambda: test_settings)
    for name in celery_module.QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.INFO)

    # Celery 启动 worker / beat 时发这个信号；有接收者就不再自己配置根 logger
    setup_logging.send(
        sender=None, loglevel=logging.DEBUG, logfile=None, format="%(message)s", colorize=False
    )

    for name in celery_module.QUIET_HTTP_LOGGERS:
        assert logging.getLogger(name).level == logging.WARNING
    [handler] = logging.getLogger().handlers
    assert isinstance(handler.formatter, ReadableFormatter)

    logging.getLogger("httpx").info(
        "HTTP Request: POST https://aip.baidubce.com/x?access_token=%s", TOKEN
    )
    logging.getLogger("app.model_hub.probe").warning("worker 日志已接管")
    out = capsys.readouterr().out
    assert "worker 日志已接管" in out
    assert TOKEN not in out
