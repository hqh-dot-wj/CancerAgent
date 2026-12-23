"""准备仓库的开发环境：建数据库和两个桶（docs/design/store-v1.md 4.1）。

在 store/backend 下运行，读同一份 .env，已经有的不动，可以反复跑：

    uv run python -m scripts.init_dev

- 数据库：连 STORE_DATABASE_URL 所在的实例，库不存在时新建；表由 alembic 建；
- 对象存储：MinIO、RustFS 这类 S3 兼容的都行。公开桶放开匿名读（只能按名字取，不能列出来），平台要从
  那里下载元数据和制品；私有桶不动。

只用于开发：staging、prod 的库、桶和权限由部署的人建，见 deploy/README.md。
"""

from __future__ import annotations

import json
import sys
from typing import Any

import boto3
import psycopg
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from psycopg import sql
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from app.config import StoreSettings, get_settings, settings_problem

MAINTENANCE_DB = "postgres"
CONNECT_TIMEOUT_SECONDS = 5


def ensure_database(settings: StoreSettings) -> bool:
    """新建了返回 True。"""
    url = make_url(settings.database_url)
    connection = psycopg.connect(
        host=url.host,
        port=url.port,
        user=url.username,
        password=url.password,
        dbname=MAINTENANCE_DB,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        autocommit=True,
    )
    with connection:
        found = connection.execute("SELECT 1 FROM pg_database WHERE datname = %s", [url.database])
        if found.fetchone() is not None:
            return False
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(url.database or "")))
    return True


def _public_read(bucket: str) -> str:
    statement = {
        "Effect": "Allow",
        "Principal": {"AWS": ["*"]},
        "Action": ["s3:GetObject"],
        "Resource": [f"arn:aws:s3:::{bucket}/*"],
    }
    return json.dumps({"Version": "2012-10-17", "Statement": [statement]})


def ensure_buckets(settings: StoreSettings) -> list[str]:
    """返回新建的桶。公开桶的读取策略每次都写一遍。"""
    client: Any = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key or None,
        aws_secret_access_key=settings.s3_secret_key.get_secret_value() or None,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
        ),
    )
    existing = {item["Name"] for item in client.list_buckets()["Buckets"]}
    wanted = (settings.s3_private_bucket, settings.s3_public_bucket)
    created = [name for name in wanted if name not in existing]
    for name in created:
        client.create_bucket(Bucket=name)
    public = settings.s3_public_bucket
    client.put_bucket_policy(Bucket=public, Policy=_public_read(public))
    return created


def main() -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        print(f"设置不对：{settings_problem(exc)}", file=sys.stderr)
        return 1
    if settings.app_env != "dev":
        print("只用于开发环境（STORE_APP_ENV=dev）", file=sys.stderr)
        return 1
    try:
        print("数据库：" + ("已新建" if ensure_database(settings) else "已经有了"))
        created = ensure_buckets(settings)
        print("桶：" + (f"新建了 {'、'.join(created)}" if created else "已经有了"))
    except (psycopg.Error, BotoCoreError, ClientError) as exc:
        print(f"连不上或者没有权限：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
