"""Celery beat 定时任务调度表（对齐 docs/architecture.md 第 6、9.3、9.6 节）。

调度清单（单实例 Celery beat 投递到 default 队列）：
- outbox 领域事件轮询投递
- 运行时心跳超时巡检（标记崩溃中断的对话运行）
- 仓库吊销列表轮询（默认每 10 分钟，发现吊销立即停用已安装工具）
- 知识库入库巡检：补投卡住的阶段、清过期上传、续删（docs/design/knowledge-v1.md 第 6.5 节）
- 知识库换模型巡检：推进或补投卡住的空间迁移（同上，第 9 节）
- 知识库评测作业巡检：补投排队太久、执行中崩溃的评测，次数用完的记失败（同上，第 8.5 节）
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

BEAT_SCHEDULE: dict[str, dict[str, Any]] = {
    "core-outbox-dispatch": {
        "task": "app.core.outbox.dispatch_pending_events",
        "schedule": timedelta(seconds=5),
        "options": {"queue": "default"},
    },
    "runtime-heartbeat-reaper": {
        "task": "app.runtime.tasks.reap_stale_runs",
        "schedule": timedelta(seconds=30),
        "options": {"queue": "default"},
    },
    "toolhub-store-revocation-poll": {
        "task": "app.toolhub.tasks.poll_store_revocations",
        "schedule": timedelta(minutes=10),
        "options": {"queue": "default"},
    },
    "model-hub-self-hosted-probe": {
        "task": "app.model_hub.tasks.probe_self_hosted_endpoints",
        "schedule": timedelta(seconds=60),
        "options": {"queue": "default"},
    },
    "knowledge-reconcile-ingest": {
        "task": "app.knowledge.tasks.reconcile_ingest",
        "schedule": timedelta(seconds=60),
        "options": {"queue": "default"},
    },
    "knowledge-reconcile-space-migrations": {
        "task": "app.knowledge.tasks.reconcile_space_migrations",
        "schedule": timedelta(seconds=60),
        "options": {"queue": "default"},
    },
    "knowledge-reconcile-eval-runs": {
        "task": "app.knowledge.tasks.reconcile_eval_runs",
        "schedule": timedelta(seconds=60),
        "options": {"queue": "default"},
    },
}
