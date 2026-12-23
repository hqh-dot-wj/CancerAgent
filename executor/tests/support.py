"""单元测试的公共件：用假驱动的配置、执行请求、假的 runsc 版本。"""

from __future__ import annotations

from typing import Any

from app.config import ExecutorSettings
from app.generated.executor.v1 import executor_pb2

RUNSC_VERSION = b"runsc version release-20250601.0\nspec: 1.1.0\n"
PINNED_RELEASE = "20250101"
TEST_IMAGE = "agentplatform-test/runtime:unit"


def make_settings(**overrides: Any) -> ExecutorSettings:
    """开发环境、假驱动、runc 模式、不开 mTLS；不读 .env。"""
    values: dict[str, Any] = {
        "app_env": "dev",
        "sandbox_driver": "fake",
        "sandbox_runtime": "runc",
        "runtime_image": TEST_IMAGE,
        "require_mtls": False,
        "warm_pool_size": 2,
        "memory_tiers_mb": (256, 512),
        "max_concurrency": 4,
        "queue_wait_ms": 200,
    }
    values.update(overrides)
    return ExecutorSettings(_env_file=None, **values)


def make_request(**overrides: Any) -> executor_pb2.ExecuteRequest:
    fields: dict[str, Any] = {
        "request_id": "req-1",
        "run_id": "run-1",
        "kind": executor_pb2.EXECUTION_KIND_CODE,
        "isolation": executor_pb2.ISOLATION_SANDBOX,
        "source": "def main():\n    return {}\n",
        "entry": "main",
        "limits": executor_pb2.ExecutionLimits(timeout_ms=2000, memory_mb=256),
    }
    fields.update(overrides)
    return executor_pb2.ExecuteRequest(**fields)


async def fake_runsc_version(path: str) -> bytes:
    return RUNSC_VERSION
