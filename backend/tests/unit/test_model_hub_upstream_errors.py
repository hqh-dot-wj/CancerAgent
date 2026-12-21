"""上游 HTTP 错误的分类：「没有这个模型」单独成类，重试和换 Key 都没用。"""

from __future__ import annotations

import json

import pytest

from app.model_hub.adapters.base import classify_upstream_http_error
from app.model_hub.domain.exceptions import (
    ModelGatewayError,
    ModelUpstreamUnavailableError,
    UpstreamModelNotFoundError,
)

pytestmark = pytest.mark.unit

# 百炼兼容模式对已下线模型的原样回包
_BAILIAN_MISSING = {
    "error": {
        "message": "Model not exist.",
        "type": "invalid_request_error",
        "param": None,
        "code": "model_not_found",
    }
}


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, json.dumps(_BAILIAN_MISSING).encode()),
        (404, b'{"error":{"message":"The model `gpt-x` does not exist","code":"model_not_found"}}'),
        (400, b'{"code":"InvalidParameter","message":"Model not exist."}'),
    ],
)
def test_missing_model_is_its_own_error(status: int, body: bytes) -> None:
    err = classify_upstream_http_error(status, body)

    assert isinstance(err, UpstreamModelNotFoundError)
    assert err.code == "MODEL_UPSTREAM_MODEL_NOT_FOUND"
    # 不怪凭据：不切 Key、不冷却；路由里有别的候选模型照常换
    assert not err.switch_key_eligible
    assert not err.mark_key_invalid
    assert err.cooldown_seconds == 0
    assert err.fallback_model_eligible
    # 上游回包只进日志，不对外
    assert "invalid_request_error" not in (err.detail or "")


def test_other_404_and_400_keep_their_old_meaning() -> None:
    bare_404 = classify_upstream_http_error(404, b"<html>Not Found</html>")
    assert isinstance(bare_404, ModelUpstreamUnavailableError)

    bad_param = classify_upstream_http_error(400, b'{"message":"temperature out of range"}')
    assert isinstance(bad_param, ModelGatewayError)
    assert bad_param.code == "MODEL_BAD_REQUEST"
