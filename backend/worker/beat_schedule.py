"""Celery beat 定时任务调度表（对齐 docs/architecture.md 第 6、9.3、9.6 节）。

调度清单（单实例 Celery beat 投递到 default 队列）：
- outbox 领域事件轮询投递
- 运行的心跳巡检：每 15 秒，心跳超时的运行标为中断（docs/design/agent-v1.md 第 14.9 节）
- 待处理项的超时巡检：每分钟，到期的确认按拒绝、人工输入按超时处理，处理完的投递恢复（同上，14.7）
- 运行的清理：每天一次，删过了保留期的调试运行和任务型运行（同上，第 11.5 节）
- MCP 服务同步：每 5 分钟，到期的服务重新取列表、比对定义（docs/design/toolhub-v1.md 3.4）
- 仓库吊销列表轮询（默认每 10 分钟，发现吊销立即停用已安装工具）
- 知识库入库巡检：补投卡住的阶段、清过期上传、续删（docs/design/knowledge-v1.md 第 6.5 节）
- 知识库换模型巡检：推进或补投卡住的空间迁移（同上，第 9 节）
- 知识库评测作业巡检：补投排队太久、执行中崩溃的评测，次数用完的记失败（同上，第 8.5 节）
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from celery.schedules import crontab

# 清理放在北京时间凌晨 3:30（beat 按 UTC）。用 crontab 而不是 timedelta(days=1)：
# beat 重启后 timedelta 从头计时，频繁重启时可能一直轮不到
PURGE_RUNS_HOUR_UTC = 19
PURGE_RUNS_MINUTE = 30
# 心跳巡检的间隔：进程被杀后，最晚「心跳超时 + 这个间隔」秒内运行被标为中断
RUNTIME_REAPER_INTERVAL_SECONDS = 15
# 待处理项的超时巡检：截止时间到了以后，最晚这么多秒内按超时处理
RUNTIME_PENDING_PATROL_SECONDS = 60

BEAT_SCHEDULE: dict[str, dict[str, Any]] = {
    "core-outbox-dispatch": {
        "task": "app.core.outbox.dispatch_pending_events",
        "schedule": timedelta(seconds=5),
        "options": {"queue": "default"},
    },
    "runtime-heartbeat-reaper": {
        "task": "app.runtime.tasks.reap_stale_runs",
        "schedule": timedelta(seconds=RUNTIME_REAPER_INTERVAL_SECONDS),
        "options": {"queue": "default"},
    },
    "runtime-expire-pending-items": {
        "task": "app.runtime.tasks.expire_pending_items",
        "schedule": timedelta(seconds=RUNTIME_PENDING_PATROL_SECONDS),
        "options": {"queue": "default"},
    },
    "runtime-purge-runs": {
        "task": "app.runtime.tasks.purge_runs",
        "schedule": crontab(minute=PURGE_RUNS_MINUTE, hour=PURGE_RUNS_HOUR_UTC),
        "options": {"queue": "default"},
    },
    # 到期的 MCP 服务重新取列表、比对定义（toolhub-v1.md 3.4）
    "toolhub-sync-due-tools": {
        "task": "app.toolhub.tasks.sync_due_tools",
        "schedule": timedelta(minutes=5),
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
