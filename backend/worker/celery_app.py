"""Celery 应用入口与三队列配置（对齐 docs/architecture.md 第 9.1 节与 ADR-09）。

队列划分：
- ingest-parse：CPU 密集型（文档解析、清洗、分块）
- ingest-embed：IO 密集型且受供应商限流约束（分批调用向量 API）
- default：其余异步与定时任务（outbox、吊销轮询、心跳巡检、组织同步等）

安全与稳定性基线：
- 只接受 JSON 序列化，严禁 pickle 反序列化；
- task_acks_late=True + task_reject_on_worker_lost=True + worker_prefetch_multiplier=1；
- worker_max_tasks_per_child 定期回收子进程，缓解文档解析/分词场景下的内存碎片。
"""

from __future__ import annotations

import os

from celery import Celery
from kombu.entity import Queue

from app.core.tasks import BaseTask
from worker.beat_schedule import BEAT_SCHEDULE

QUEUE_DEFAULT = "default"
QUEUE_INGEST_PARSE = "ingest-parse"
QUEUE_INGEST_EMBED = "ingest-embed"

TASK_QUEUES: tuple[Queue, ...] = (
    Queue(QUEUE_DEFAULT),  # type: ignore[no-untyped-call]
    Queue(QUEUE_INGEST_PARSE),  # type: ignore[no-untyped-call]
    Queue(QUEUE_INGEST_EMBED),  # type: ignore[no-untyped-call]
)

TASK_ROUTES: dict[str, dict[str, str]] = {
    "app.knowledge.ingest.parse_*": {"queue": QUEUE_INGEST_PARSE},
    "app.knowledge.ingest.chunk_*": {"queue": QUEUE_INGEST_PARSE},
    "app.knowledge.ingest.embed_*": {"queue": QUEUE_INGEST_EMBED},
    "app.knowledge.tasks.parse_*": {"queue": QUEUE_INGEST_PARSE},
    "app.knowledge.tasks.embed_*": {"queue": QUEUE_INGEST_EMBED},
    "*": {"queue": QUEUE_DEFAULT},
}


def create_celery_app(
    *,
    broker_url: str | None = None,
    result_backend: str | None = None,
    max_tasks_per_child: int | None = None,
) -> Celery:
    """构造并配置平台 Celery 实例。"""
    resolved_broker = (
        broker_url
        or os.environ.get("CELERY_BROKER_URL")
        or os.environ.get("REDIS_URL")
        or "redis://localhost:6379/1"
    )
    resolved_backend = (
        result_backend
        or os.environ.get("CELERY_RESULT_BACKEND")
        or os.environ.get("REDIS_URL")
        or "redis://localhost:6379/2"
    )
    resolved_max_tasks = (
        max_tasks_per_child
        if max_tasks_per_child is not None
        else int(os.environ.get("CELERY_WORKER_MAX_TASKS_PER_CHILD", "200"))
    )

    instance = Celery(
        "agent_platform",
        broker=resolved_broker,
        backend=resolved_backend,
        task_cls=BaseTask,
        include=[
            "app.core.outbox",
            "app.iam.tasks",
            "app.model_hub.tasks",
            "app.knowledge.tasks",
            "app.toolhub.tasks",
            "app.agent.tasks",
            "app.runtime.tasks",
        ],
    )
    soft_limit = int(os.environ.get("CELERY_TASK_SOFT_TIME_LIMIT_SECONDS", "300"))
    hard_limit = int(os.environ.get("CELERY_TASK_TIME_LIMIT_SECONDS", "360"))
    instance.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_default_queue=QUEUE_DEFAULT,
        task_queues=TASK_QUEUES,
        task_routes=TASK_ROUTES,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_track_started=True,
        task_soft_time_limit=soft_limit,
        task_time_limit=hard_limit,
        broker_transport_options={"socket_connect_timeout": 5.0, "socket_timeout": 5.0},
        result_backend_transport_options={"socket_connect_timeout": 5.0, "socket_timeout": 5.0},
        worker_prefetch_multiplier=1,
        worker_max_tasks_per_child=resolved_max_tasks,
        broker_connection_retry_on_startup=True,
        beat_schedule=BEAT_SCHEDULE,
    )
    return instance


celery_app = create_celery_app()
