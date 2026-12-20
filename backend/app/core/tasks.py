"""Celery 幂等任务基类（BaseTask）。

对齐 docs/architecture.md 第 9.1 节与 ADR-09：
- 默认开启 acks_late=True 与 reject_on_worker_lost=True，防止 Worker 崩溃丢任务；
- 默认指数退避 + 抖动重试，避免故障恢复期雪崩；
- 自动将 Celery task_id 绑定到 request_id_var，打通异步任务结构化日志追踪。
"""

from __future__ import annotations

import logging
from typing import Any

from celery import Task

from app.core.logging import request_id_var

logger = logging.getLogger("app.worker.task")


class BaseTask(Task):  # type: ignore[misc]
    """平台所有 Celery 异步任务继承的幂等基类。"""

    abstract = True
    acks_late = True
    reject_on_worker_lost = True
    retry_backoff = True
    retry_backoff_max = 600
    retry_jitter = True
    max_retries = 3

    def before_start(self, task_id: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        request_id_var.set(task_id)
        logger.info("Task starting: %s (id=%s)", self.name, task_id)

    def on_retry(
        self,
        exc: Exception,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        logger.warning("Task retrying: %s (id=%s, err=%s)", self.name, task_id, exc)

    def on_failure(
        self,
        exc: Exception,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        logger.error("Task failed: %s (id=%s, err=%s)", self.name, task_id, exc)

    def after_return(
        self,
        status: str,
        retval: Any,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        request_id_var.set("")
