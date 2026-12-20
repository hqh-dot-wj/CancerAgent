"""Celery beat 定时任务调度表（对齐 docs/architecture.md 第 6、9.3、9.6 节）。

调度清单（单实例 Celery beat 投递到 default 队列）：
- outbox 领域事件轮询投递
- 运行时心跳超时巡检（标记崩溃中断的对话运行）
- 仓库吊销列表轮询（默认每 10 分钟，发现吊销立即停用已安装工具）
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
}
