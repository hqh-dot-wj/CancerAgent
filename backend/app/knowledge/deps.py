"""知识库接口的依赖：模型中心、对象存储、任务队列、配置。

路由测试用 app.dependency_overrides 把这几个换成替身（tests/helpers/knowledge_app.py）。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request

from app.core.config import Settings
from app.core.errors import AppError
from app.core.http_safety import ResponseTooLargeError, SafeHttpClient, SSRFBlockedError
from app.iam.deps import DbSessionDep, app_settings
from app.iam.errors import uninitialized
from app.knowledge.errors import file_too_large, web_fetch_failed
from app.knowledge.ports import FetchedWebPage, ModelHubPort, ObjectStorage, TaskQueue, WebFetcher
from app.model_hub.service import ModelHubDeps, build_model_hub_service

__all__ = [
    "KnowledgeSettingsDep",
    "ModelHubPortDep",
    "ObjectStorageDep",
    "TaskQueueDep",
    "WebFetcherDep",
    "get_model_hub_port",
    "get_object_storage",
    "get_task_queue",
    "get_web_fetcher",
]

WEB_FETCH_TIMEOUT_SECONDS = 20.0
WEB_FETCH_USER_AGENT = "AgentPlatform-KnowledgeBot/1.0"
HTTP_OK_MIN = 200
HTTP_OK_MAX = 300


def get_model_hub_port(request: Request, session: DbSessionDep) -> ModelHubPort:
    """和请求共用一个会话：模型中心里的读写随请求一起提交或回滚。"""
    deps = ModelHubDeps.from_app_state(request.app.state)
    if deps is None:
        raise uninitialized("模型中心未就绪")
    return build_model_hub_service(deps, session)


def get_object_storage(request: Request) -> ObjectStorage:
    storage = getattr(request.app.state, "storage", None)
    if storage is None:
        raise uninitialized("对象存储未就绪")
    port: ObjectStorage = storage
    return port


def get_task_queue(request: Request) -> TaskQueue:
    queue = getattr(request.app.state, "task_queue", None)
    if queue is None:
        raise uninitialized("任务队列未就绪")
    port: TaskQueue = queue
    return port


class _SafeHttpWebFetcher:
    """生产默认网页抓取器：经 SafeHttpClient 防 SSRF、DNS 钉扎并限制最大字节。"""

    def __init__(self, settings: Settings) -> None:
        self._proxy_url = settings.egress_proxy_url

    async def fetch(self, url: str, *, max_bytes: int) -> FetchedWebPage:
        headers = {"User-Agent": WEB_FETCH_USER_AGENT, "Accept": "text/html,text/plain,*/*;q=0.8"}
        try:
            async with SafeHttpClient(
                proxy_url=self._proxy_url,
                allow_private=False,
                timeout_seconds=WEB_FETCH_TIMEOUT_SECONDS,
                max_response_bytes=max_bytes,
            ) as client:
                resp = await client.request("GET", url, headers=headers)
        except SSRFBlockedError:
            raise
        except ResponseTooLargeError as exc:
            raise file_too_large(max_bytes) from exc
        except AppError:
            raise
        except Exception as exc:
            raise web_fetch_failed("目标网页无法连接或读取超时") from exc
        if not (HTTP_OK_MIN <= resp.status_code < HTTP_OK_MAX):
            raise web_fetch_failed(f"目标网页返回 HTTP {resp.status_code}")
        raw_ct = resp.headers.get("content-type", "text/html")
        content_type = raw_ct.split(";", 1)[0].strip().lower() or "text/html"
        return FetchedWebPage(
            final_url=str(resp.request.url), content_type=content_type, body=resp.content
        )


def get_web_fetcher(settings: KnowledgeSettingsDep) -> WebFetcher:
    return _SafeHttpWebFetcher(settings)


ModelHubPortDep = Annotated[ModelHubPort, Depends(get_model_hub_port)]
ObjectStorageDep = Annotated[ObjectStorage, Depends(get_object_storage)]
TaskQueueDep = Annotated[TaskQueue, Depends(get_task_queue)]
WebFetcherDep = Annotated[WebFetcher, Depends(get_web_fetcher)]
KnowledgeSettingsDep = Annotated[Settings, Depends(app_settings)]
