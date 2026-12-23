"""发布变动：目录、targets、吊销清单、公开桶和版本的状态（docs/design/store-v1.md 4.8、5.3、5.4）。

客户端是 tuf.ngclient，对着本机的服务器同步，和平台用的是同一个库。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import select, update

from app.enums import JobKind, TufRole, VersionStatus
from app.ids import utcnow
from app.jobs.context import JobContext
from app.jobs.tables import JobTable
from app.packages.tables import PackageTable
from app.storage import Bucket, upload_key
from app.tuf import issuing
from app.tuf.errors import RootMissingError
from tests.support.audits import audit_rows
from tests.support.packages import (
    FUNCTION_ID,
    SKILL_ID,
    function_manifest,
    function_package,
    skill_package,
)
from tests.support.rule_images import png
from tests.support.signing import (
    CATALOG,
    REVOCATIONS,
    Client,
    PublicServer,
    Repository,
    open_repository,
    package_versions,
    serve_public,
)
from tests.support.storage import MemoryStorage

pytestmark = pytest.mark.integration

SCHEMAS = Path(__file__).resolve().parents[4] / "docs" / "api" / "agentpkg"
FUNCTION_DIR = f"packages/{FUNCTION_ID}/1.0.0"
FUNCTION_ARTIFACT = f"{FUNCTION_DIR}/echo-tool-1.0.0.agentpkg"


@pytest.fixture
def server(storage: MemoryStorage) -> Iterator[PublicServer]:
    with serve_public(storage) as running:
        yield running


def _check_schemas(client: Client) -> None:
    """两份文件都符合平台按它读的 schema。"""
    for path, name in ((CATALOG, "catalog-v1"), (REVOCATIONS, "revocations-v1")):
        schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(client.document(path))


def function_version(version: str, **overrides: object) -> bytes:
    return function_package(function_manifest(version=version, **overrides))


async def test_first_publish_builds_every_role(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context, published=False)
    async with job_context.session_factory() as session:
        kinds = list(await session.scalars(select(JobTable.kind)))
    assert kinds == [JobKind.PUBLISH_CHANGES.value], "发布 root 以后要自动排上第一次发布"

    await repository.publish()
    assert await repository.versions() == dict.fromkeys(TufRole, 1)
    client = Client(server, repository.current_root, tmp_path).sync()
    assert (client.catalog(), client.revocations()) == ([], [])
    _check_schemas(client)


async def test_without_root_the_job_says_what_to_do(job_context: JobContext) -> None:
    assert isinstance(job_context.storage, MemoryStorage)
    repository = Repository(job_context, job_context.storage, job_context.signers)
    with pytest.raises(RootMissingError, match="root publish"):
        await repository.publish()
    with pytest.raises(RootMissingError, match="root publish"):
        await repository.resign()
    assert job_context.storage.objects == {}


async def test_published_package_can_be_downloaded(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context)
    icon = png(32, 32)
    data = function_package(extra={"icon.png": icon})
    version_id = await repository.approve(data)
    await repository.publish()

    client = Client(server, repository.current_root, tmp_path).sync()
    _check_schemas(client)
    (package,) = client.catalog()
    (entry,) = package["versions"]
    row = await repository.version(version_id)
    assert (package["id"], package["type"]) == (FUNCTION_ID, "function")
    assert (package["displayName"], package["summary"]) == ("回声", "把输入的文字原样返回")
    assert package["publisher"] == {"name": "example", "displayName": "example 科技"}
    assert entry == {
        "version": "1.0.0",
        "status": "published",
        "publishedAt": f"{row.published_at:%Y-%m-%dT%H:%M:%SZ}",
        "platform": ">=1.0,<2",
        "runtime": [],
        "risk": "L0",
        "permissions": row.permissions,
        "permissionsSha256": row.permissions_sha256,
        "artifact": FUNCTION_ARTIFACT,
        "readme": f"{FUNCTION_DIR}/README.md",
        "icon": f"{FUNCTION_DIR}/icon.png",
    }
    assert client.download(entry["artifact"]) == data
    assert client.download(entry["readme"]) == "# 回声\n".encode()
    assert client.download(entry["icon"]) == icon
    assert client.info(FUNCTION_ARTIFACT).custom == {
        "status": "published",
        "type": "function",
        "risk": "L0",
        "permissionsSha256": row.permissions_sha256,
    }
    assert (row.status, row.pending_status) == ("published", None)
    _, event = await audit_rows(repository.ctx.session_factory, "signing.publish")
    assert (event.actor_id, event.target_type, event.outcome) == ("system", "tuf", "success")
    assert event.summary == {
        "targets": 2,
        "snapshot": 2,
        "timestamp": 2,
        "published": [f"{FUNCTION_ID}@1.0.0"],
    }


async def test_public_files_carry_cache_headers(job_context: JobContext) -> None:
    """只有 timestamp.json 会被覆盖，CDN 最多缓存 60 秒；其余的名字里带版本或哈希。"""
    repository = await open_repository(job_context)
    await repository.approve(function_package())
    await repository.publish()
    headers = {
        key: value
        for (bucket, key), value in repository.storage.headers.items()
        if bucket == "public"
    }
    assert headers.pop("metadata/timestamp.json") == ("application/json", "public, max-age=60")
    assert {cache for _, cache in headers.values()} == {"public, max-age=31536000, immutable"}
    digest = hashlib.sha256("# 回声\n".encode()).hexdigest()
    readme = f"targets/{FUNCTION_DIR}/{digest}.README.md"
    assert headers[readme][0] == "text/markdown; charset=utf-8"


async def test_unchanged_state_issues_nothing(job_context: JobContext) -> None:
    repository = await open_repository(job_context)
    await repository.approve(function_package())
    await repository.publish()
    before = (len(await repository.metadata_rows()), dict(repository.storage.objects))
    repository.at(utcnow() + timedelta(hours=1))
    await repository.publish()
    assert (len(await repository.metadata_rows()), dict(repository.storage.objects)) == before
    assert len(await audit_rows(repository.ctx.session_factory, "signing.publish")) == 2


async def test_catalog_bytes_depend_only_on_the_state(job_context: JobContext) -> None:
    """包、版本的排列和写库的先后无关；版本从高到低，1.10.0 在 1.9.0 前面。"""
    repository = await open_repository(job_context)
    for version in ("1.9.0", "2.0.0-rc.1", "1.10.0"):
        await repository.approve(function_version(version))
    await repository.approve(skill_package())
    await repository.publish()
    targets = await repository.targets()
    digest = targets.targets[CATALOG].hashes["sha256"]
    raw = await repository.storage.get(Bucket.PUBLIC, f"targets/catalog/v1/{digest}.index.json")
    catalog = json.loads(raw)
    assert [package["id"] for package in catalog["packages"]] == [FUNCTION_ID, SKILL_ID]
    versions = [item["version"] for item in catalog["packages"][0]["versions"]]
    assert versions == ["2.0.0-rc.1", "1.10.0", "1.9.0"]
    assert (
        raw
        == json.dumps(catalog, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )


async def test_catalog_names_come_from_the_reviewed_version(job_context: JobContext) -> None:
    """package 表里是最近一次上传的名称，可能还没审核过，不能进目录；预发布版的名称也不算数。"""
    repository = await open_repository(job_context)
    await repository.approve(function_version("1.0.0", displayName="旧名称"))
    await repository.approve(function_version("1.1.0", displayName="新名称"))
    await repository.approve(function_version("2.0.0-rc.1", displayName="试用名称"))
    async with job_context.session_factory() as session, session.begin():
        await session.execute(update(PackageTable).values(display_name="没审核过的名称"))
    await repository.publish()
    targets = await repository.targets()
    digest = targets.targets[CATALOG].hashes["sha256"]
    raw = await repository.storage.get(Bucket.PUBLIC, f"targets/catalog/v1/{digest}.index.json")
    assert json.loads(raw)["packages"][0]["displayName"] == "新名称"


async def test_oversized_targets_are_reported(
    job_context: JobContext, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repository = await open_repository(job_context)
    await repository.approve(function_package())
    await repository.publish()
    assert "4 MiB" not in caplog.text
    monkeypatch.setattr(issuing, "TARGETS_COMFORTABLE_BYTES", 1000)
    await repository.approve(function_version("1.1.0"))
    await repository.publish()
    assert "targets 超过了 4 MiB" in caplog.text


async def test_withdraw_and_restore(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context)
    data = function_package()
    version_id = await repository.approve(data)
    published = utcnow() - timedelta(hours=2)
    repository.at(published)
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()

    repository.at(published + timedelta(hours=1))
    await repository.request(version_id, VersionStatus.WITHDRAWN, withdrawn_by="acc_owner")
    await repository.publish()
    row = await repository.version(version_id)
    assert (row.status, row.pending_status, row.withdrawn_by) == ("withdrawn", None, "acc_owner")
    assert row.withdrawn_at == (published + timedelta(hours=1)).replace(microsecond=0)
    client.sync()
    assert package_versions(client.catalog()) == {FUNCTION_ID: {"1.0.0": "withdrawn"}}
    assert client.info(FUNCTION_ARTIFACT).custom["status"] == "withdrawn"
    assert client.download(FUNCTION_ARTIFACT) == data, "撤回以后文件还在，已装的平台照常用"

    repository.at(published + timedelta(hours=2))
    await repository.request(version_id, VersionStatus.PUBLISHED)
    await repository.publish()
    row = await repository.version(version_id)
    assert (row.status, row.pending_status) == ("published", None)
    assert (row.withdrawn_at, row.withdrawn_by) == (None, None)
    assert row.published_at == published.replace(microsecond=0), "恢复不改上架时间"
    client.sync()
    assert package_versions(client.catalog()) == {FUNCTION_ID: {"1.0.0": "published"}}
    assert client.info(FUNCTION_ARTIFACT).custom["status"] == "published"
    assert client.revocations() == []


async def test_revoke_removes_files_and_lists_the_version(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context)
    data = function_package(extra={"icon.png": png(16, 16)})
    revoked_id = await repository.approve(data)
    await repository.approve(function_version("1.1.0"))
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()

    note = "依赖里有漏洞"
    await repository.request(
        revoked_id, VersionStatus.REVOKED, revoked_reason="vulnerability", revoked_note=note
    )
    await repository.publish()
    row = await repository.version(revoked_id)
    assert (row.status, row.pending_status) == ("revoked", None)
    client.sync()
    _check_schemas(client)
    assert package_versions(client.catalog()) == {FUNCTION_ID: {"1.1.0": "published"}}
    assert client.revocations() == [
        {
            "package": FUNCTION_ID,
            "version": "1.0.0",
            "sha256": hashlib.sha256(data).hexdigest(),
            "reason": "vulnerability",
            "note": note,
            "revokedAt": f"{row.revoked_at:%Y-%m-%dT%H:%M:%SZ}",
        }
    ]
    assert client.info(FUNCTION_ARTIFACT) is None, "从 targets 里删掉，TUF 这一层就下载不了"
    assert repository.public_keys(f"targets/{FUNCTION_DIR}/") == []
    archived = await repository.storage.get(Bucket.PRIVATE, upload_key(revoked_id))
    assert archived == data
    assert len(repository.public_keys(f"targets/packages/{FUNCTION_ID}/1.1.0/")) == 2


async def test_revoked_while_signing_is_listed_but_never_published(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_package())
    await repository.request(version_id, VersionStatus.REVOKED)
    await repository.publish()
    row = await repository.version(version_id)
    assert (row.status, row.published_at) == ("revoked", None)
    client = Client(server, repository.current_root, tmp_path).sync()
    assert client.catalog() == []
    assert [item["version"] for item in client.revocations()] == ["1.0.0"]
    assert client.revocations()[0]["note"] == ""
    assert client.info(FUNCTION_ARTIFACT) is None
    assert repository.public_keys("targets/packages/") == []


async def test_revoking_the_last_version_drops_the_package(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    """目录的 schema 要求一个包至少有一个版本。"""
    repository = await open_repository(job_context)
    version_id = await repository.approve(function_package())
    await repository.publish()
    await repository.request(version_id, VersionStatus.REVOKED)
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()
    assert client.catalog() == []
    _check_schemas(client)


async def test_one_publish_merges_every_change(
    job_context: JobContext, server: PublicServer, tmp_path: Path
) -> None:
    repository = await open_repository(job_context)
    kept, revoked = [
        await repository.approve(function_version(version)) for version in ("1.0.0", "1.1.0")
    ]
    await repository.publish()
    await repository.request(kept, VersionStatus.WITHDRAWN)
    await repository.request(revoked, VersionStatus.REVOKED)
    await repository.approve(function_version("1.2.0"))
    await repository.publish()
    client = Client(server, repository.current_root, tmp_path).sync()
    assert package_versions(client.catalog()) == {
        FUNCTION_ID: {"1.2.0": "published", "1.0.0": "withdrawn"}
    }
    assert [item["version"] for item in client.revocations()] == ["1.1.0"]
    assert (await repository.versions())[TufRole.TARGETS] == 3, "三个变动合并成一次更新"
