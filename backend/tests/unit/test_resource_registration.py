"""api 和 worker 登记的资源解析器是同一份（app/resolvers.py），漏一种就失败。"""

from __future__ import annotations

import pytest

from app.iam.permissions import ResourceType
from app.main import create_app
from app.runtime.deps import worker_resource_registry

pytestmark = pytest.mark.unit

# 工具在 M2.3 才登记解析器
NOT_YET_REGISTERED = frozenset({ResourceType.TOOL})


def test_api_and_worker_register_the_same_resource_types() -> None:
    app = create_app(validate_settings_on_startup=False)
    api_types = set(app.state.iam_resources.types())
    worker_types = set(worker_resource_registry().types())
    assert api_types == worker_types == set(ResourceType) - NOT_YET_REGISTERED
