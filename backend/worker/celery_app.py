"""Celery 应用入口与五队列配置（对齐 docs/architecture.md 第 9.1 节与 ADR-09）。

队列划分：
- ingest-parse：CPU 密集型（文档解析、清洗、分块）
- ingest-embed：IO 密集型且受供应商限流约束（分批调用向量 API）
- ingest-ocr：提交与轮询外部 OCR 作业，长时间等待上游，和解析、向量化互不占槽
- runtime：任务型智能体的运行（docs/design/agent-v1.md 第 14.11 节），一次可能跑二十多分钟，
  不占其他队列的槽
- default：其余异步与定时任务（outbox、吊销轮询、运行的心跳巡检与清理、组织同步等）

worker 不带 -Q 时消费 TASK_QUEUES 里的全部队列；按队列拆开部署时，每个队列都要有 worker。

安全与稳定性基线：
- 只接受 JSON 序列化，严禁 pickle 反序列化；
- task_acks_late=True + task_reject_on_worker_lost=True + worker_prefetch_multiplier=1；
- worker_max_tasks_per_child 定期回收子进程，缓解文档解析/分词场景下的内存碎片；
- 日志由 configure_worker_logging 接管：和 API 进程同一套格式与密钥脱敏，httpx 只记 WARNING。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from celery import Celery
from celery.signals import setup_logging
from kombu.entity import Queue

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.tasks import BaseTask
from worker.beat_schedule import BEAT_SCHEDULE

# httpx 在 INFO 级别打印完整请求 URL，查询串里可能带 access_token（如百度 AIP）
QUIET_HTTP_LOGGERS = ("httpx", "httpcore")

QUEUE_DEFAULT = "default"
QUEUE_INGEST_PARSE = "ingest-parse"
QUEUE_INGEST_EMBED = "ingest-embed"
QUEUE_INGEST_OCR = "ingest-ocr"
QUEUE_RUNTIME = "runtime"

# Redis broker 把已投递、未确认的消息在这么久之后重投（task_acks_late）。要比最长的任务长：
# 任务型运行的 execute_run 硬时限是 7800 秒，默认的 3600 秒会让长运行被重投一次
BROKER_VISIBILITY_TIMEOUT_SECONDS = 14_400


def _queue(name: str) -> Queue:
    """kombu 没有类型：经 Any 调用构造函数，免得每行都加 ignore。"""
    factory: Any = Queue
    queue: Queue = factory(name)
    return queue


TASK_QUEUES: tuple[Queue, ...] = (
    _queue(QUEUE_DEFAULT),
    _queue(QUEUE_INGEST_PARSE),
    _queue(QUEUE_INGEST_EMBED),
    _queue(QUEUE_INGEST_OCR),
    _queue(QUEUE_RUNTIME),
)

TASK_ROUTES: dict[str, dict[str, str]] = {
    # 知识库任务名统一以 app.knowledge.tasks. 开头（app/knowledge/task_names.py）
    "app.knowledge.tasks.parse_*": {"queue": QUEUE_INGEST_PARSE},
    "app.knowledge.tasks.chunk_*": {"queue": QUEUE_INGEST_PARSE},
    "app.knowledge.tasks.retokenize_*": {"queue": QUEUE_INGEST_PARSE},
    "app.knowledge.tasks.embed_*": {"queue": QUEUE_INGEST_EMBED},
    "app.knowledge.tasks.ocr_*": {"queue": QUEUE_INGEST_OCR},
    # 图片理解调外部视觉模型，和 OCR 共用队列与限流
    "app.knowledge.tasks.describe_*": {"queue": QUEUE_INGEST_OCR},
    # 执行和恢复运行进 runtime（恢复跑的也是一整段运行，时限同 execute_run）；巡检、清理是定时任务，
    # 走 default
    "app.runtime.tasks.execute_run": {"queue": QUEUE_RUNTIME},
    "app.runtime.tasks.resume_run": {"queue": QUEUE_RUNTIME},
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
        broker_transport_options={
            "socket_connect_timeout": 5.0,
            "socket_timeout": 5.0,
            "visibility_timeout": BROKER_VISIBILITY_TIMEOUT_SECONDS,
        },
        result_backend_transport_options={"socket_connect_timeout": 5.0, "socket_timeout": 5.0},
        worker_prefetch_multiplier=1,
        worker_max_tasks_per_child=resolved_max_tasks,
        broker_connection_retry_on_startup=True,
        beat_schedule=BEAT_SCHEDULE,
    )
    return instance


def configure_worker_logging(**_: Any) -> None:
    """接管 Celery 的日志初始化（setup_logging 信号）：worker 与 beat 启动时调用。

    连上这个信号后 Celery 不再自己配置根 logger；级别取 LOG_LEVEL，不看命令行的 -l。
    """
    settings = get_settings()
    configure_logging(
        settings.log_level,
        json_output=settings.log_json_output(),
        known_secrets=settings.log_redaction_secrets(),
    )
    # 这是安全要求而不只是降噪：不依赖 configure_logging 里的降噪清单
    for name in QUIET_HTTP_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


setup_logging.connect(configure_worker_logging, weak=False)

celery_app = create_celery_app()
