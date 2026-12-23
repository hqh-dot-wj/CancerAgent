"""对象存储预签名：浏览器用的对外地址（S3_PUBLIC_ENDPOINT_URL）。

预签名只在本地算签名、不发请求，所以这里直接用真实的 boto3 客户端生成，不需要存储服务。
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.storage import (
    UNNAMED_FILE,
    S3StorageClient,
    attachment_disposition,
    filename_or_unnamed,
)

pytestmark = pytest.mark.unit

INTERNAL = "http://minio:9000"
PUBLIC = "https://files.example.com"
KEY = "raw/kb/doc/a.pdf"
MAX_BYTES = 1024


@pytest.fixture
def make_client(test_settings: Settings) -> Callable[[str | None], S3StorageClient]:
    def build(public: str | None) -> S3StorageClient:
        settings = test_settings.model_copy(
            update={
                "s3_endpoint_url": INTERNAL,
                "s3_public_endpoint_url": public,
                "s3_access_key": "ak",
                "s3_secret_key": SecretStr("sk"),
            }
        )
        return S3StorageClient(settings)

    return build


def _origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


@pytest.mark.parametrize(("public", "expected"), [(None, INTERNAL), (PUBLIC, PUBLIC)])
def test_presigned_urls_use_public_endpoint(
    make_client: Callable[[str | None], S3StorageClient], public: str | None, expected: str
) -> None:
    client = make_client(public)
    post = client.presign_post(KEY, max_bytes=MAX_BYTES, content_type="application/pdf")
    assert _origin(post.url) == expected
    assert _origin(client.presign_get_url(KEY)) == expected
    assert _origin(client.presign_put_url(KEY)) == expected


def test_server_side_calls_keep_internal_endpoint(
    make_client: Callable[[str | None], S3StorageClient],
) -> None:
    client = make_client(PUBLIC)
    assert client._client.meta.endpoint_url == INTERNAL
    assert client._presign_client.meta.endpoint_url == PUBLIC


def test_without_public_endpoint_one_client_is_shared(
    make_client: Callable[[str | None], S3StorageClient],
) -> None:
    client = make_client(None)
    assert client._presign_client is client._client


def test_download_url_carries_original_filename(
    make_client: Callable[[str | None], S3StorageClient],
) -> None:
    """给了 filename 时签进 response-content-disposition，浏览器按原文件名保存；不给时不带。"""
    client = make_client(PUBLIC)
    url = client.presign_get_url(KEY, expires_in=60, filename="产品 手册.pdf")
    [disposition] = parse_qs(urlsplit(url).query)["response-content-disposition"]
    assert disposition == attachment_disposition("产品 手册.pdf")
    assert "filename*=UTF-8''%E4%BA%A7%E5%93%81%20%E6%89%8B%E5%86%8C.pdf" in disposition
    assert "response-content-disposition" not in client.presign_get_url(KEY)


@pytest.mark.parametrize("name", ["", " ", "\u3000", " .", "..", "图表/", "图表/ "])
def test_a_name_with_nothing_left_still_downloads(
    make_client: Callable[[str | None], S3StorageClient], name: str
) -> None:
    """产出文件的名字是脚本起的：规整以后什么都不剩的，也要有一个能下载的名字。"""
    filename = filename_or_unnamed(name)

    assert filename == UNNAMED_FILE
    assert "response-content-disposition" in make_client(None).presign_get_url(
        KEY, filename=filename
    )


def test_other_names_are_only_cleaned() -> None:
    assert filename_or_unnamed("图表/周报 1.pdf") == "周报 1.pdf"
    assert filename_or_unnamed("a\nb.pdf") == "a_b.pdf"
