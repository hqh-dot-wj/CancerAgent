"""模型中心 v2 管理接口子路由（docs/design/model-hub-v2.md 第 8.1 节），由 router.py 汇总。"""

from app.model_hub.api import models, providers, routes, spaces, usage

__all__ = ["SUBROUTERS"]

SUBROUTERS = (
    usage.router,
    providers.router,
    models.router,
    routes.router,
    spaces.router,
)
