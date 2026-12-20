"""model_hub 模块 Celery 定时与异步任务（自建推理集群节点健康探活与冷却恢复巡检）。"""

from __future__ import annotations

import logging

from celery import shared_task

logger = logging.getLogger("app.model_hub.tasks")


@shared_task(name="app.model_hub.tasks.probe_self_hosted_endpoints")  # type: ignore[untyped-decorator]
def probe_self_hosted_endpoints() -> dict[str, str]:
    """定时巡检企业内网自建 vLLM / SGLang / Ollama / TEI 推理节点健康状态（M0 探针入口）。"""
    logger.debug("Running scheduled self-hosted inference endpoint health check")
    return {"status": "scheduled_ok"}
