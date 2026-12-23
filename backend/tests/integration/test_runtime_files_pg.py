"""产出文件的下载接口（docs/design/store-v1.md 10.5），PostgreSQL。

- 能看这次运行的人拿到预签名地址，按附件下载，名字是文件自己的名字，规整后是空的给兜底名；
- 子运行（最多两层）产出的文件从父运行也能下；反过来、别的运行的都是 404；
- 看不到这次运行的人 404 RUN_NOT_FOUND，不说文件在不在；
- 过了保留期、对象已经删掉的 410。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.storage import UNNAMED_FILE, run_file_key
from app.runtime.router import RUNTIME_API_PREFIX
from app.runtime.tables import RunFileTable, RunTable
from tests.helpers.agent_seed import seed_agent, seed_run
from tests.helpers.knowledge_app import create_user
from tests.helpers.runtime_app import RuntimeTestApp, build_runtime_app

pytestmark = pytest.mark.integration


@dataclass
class Links:
    """记下签了哪些地址。"""

    signed: list[tuple[str, int | None, str | None]] = field(default_factory=list)

    def presign_get_url(
        self, key: str, *, expires_in: int | None = None, filename: str | None = None
    ) -> str:
        self.signed.append((key, expires_in, filename))
        return f"https://files.example.test/{key}?sig=1"


@pytest.fixture
async def rapp(
    pg_session_factory: async_sessionmaker[AsyncSession], test_settings: Settings
) -> AsyncIterator[RuntimeTestApp]:
    harness = build_runtime_app(pg_session_factory, settings=test_settings)
    harness.app.state.storage = Links()
    try:
        yield harness
    finally:
        await harness.aclose()


def run_file(run_id: uuid.UUID, name: str, **overrides: Any) -> RunFileTable:
    values: dict[str, Any] = {
        "id": f"rf_{uuid.uuid4().hex}",
        "run_id": run_id,
        "step_id": uuid.uuid4(),
        "name": name,
        "mime_type": "application/pdf",
        "size": 1024,
        "sha256": "0" * 64,
        "expires_at": datetime.now(UTC) + timedelta(days=30),
        **overrides,
    }
    values.setdefault("object_key", run_file_key(str(run_id), values["id"]))
    return RunFileTable(**values)


@dataclass(frozen=True, slots=True)
class Tree:
    """三层运行（顶层、子、孙）和一个不相干的运行，各有一个文件；键是运行的叫法。"""

    runs: dict[str, str]
    files: dict[str, str]


async def seed_tree(rapp: RuntimeTestApp, owner_id: str) -> Tree:
    async with rapp.factory() as session:
        agent = await seed_agent(session, owner_id=owner_id)
        rows: dict[str, RunTable] = {}
        for name, parent in (("top", None), ("child", "top"), ("grand", "child"), ("other", None)):
            row = await seed_run(session, agent, created_by=owner_id)
            row.parent_run_id = None if parent is None else rows[parent].id
            rows[name] = row
        files = {name: run_file(row.id, f"charts/{name}.pdf") for name, row in rows.items()}
        session.add_all(files.values())
        await session.commit()
        return Tree(
            runs={name: str(row.id) for name, row in rows.items()},
            files={name: row.id for name, row in files.items()},
        )


async def download(client: httpx.AsyncClient, run_id: str, file_id: str) -> httpx.Response:
    return await client.get(f"{RUNTIME_API_PREFIX}/runs/{run_id}/files/{file_id}")


async def test_the_initiator_gets_an_attachment_link(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    tree = await seed_tree(rapp, owner.id)
    client = await rapp.login(owner)
    response = await download(client, tree.runs["top"], tree.files["top"])
    assert response.status_code == HTTPStatus.OK, response.text
    body = response.json()
    key = run_file_key(tree.runs["top"], tree.files["top"])
    assert body["url"] == f"https://files.example.test/{key}?sig=1"
    assert body["filename"] == "top.pdf"
    assert rapp.app.state.storage.signed == [(key, 300, "top.pdf")]


@pytest.mark.parametrize("name", [" ", "charts/\u3000"])
async def test_a_file_without_a_usable_name_can_be_downloaded(
    rapp: RuntimeTestApp, name: str
) -> None:
    owner = await create_user(rapp.factory, "owner")
    tree = await seed_tree(rapp, owner.id)
    async with rapp.factory() as session:
        row = run_file(uuid.UUID(tree.runs["top"]), name)
        session.add(row)
        await session.commit()
        file_id, key = row.id, row.object_key
    client = await rapp.login(owner)
    response = await download(client, tree.runs["top"], file_id)
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json()["filename"] == UNNAMED_FILE
    assert rapp.app.state.storage.signed == [(key, 300, UNNAMED_FILE)]


@pytest.mark.parametrize(
    ("viewed", "owner", "status"),
    [
        ("top", "child", HTTPStatus.OK),
        ("top", "grand", HTTPStatus.OK),
        ("child", "grand", HTTPStatus.OK),
        ("child", "top", HTTPStatus.NOT_FOUND),
        ("grand", "child", HTTPStatus.NOT_FOUND),
        ("top", "other", HTTPStatus.NOT_FOUND),
    ],
)
async def test_files_are_visible_downwards_only(
    rapp: RuntimeTestApp, viewed: str, owner: str, status: HTTPStatus
) -> None:
    user = await create_user(rapp.factory, "owner")
    tree = await seed_tree(rapp, user.id)
    client = await rapp.login(user)
    response = await download(client, tree.runs[viewed], tree.files[owner])
    assert response.status_code == status, response.text
    if status == HTTPStatus.NOT_FOUND:
        assert response.json()["code"] == "RUN_FILE_NOT_FOUND"
        assert rapp.app.state.storage.signed == []


async def test_people_who_cannot_see_the_run_cannot_download(rapp: RuntimeTestApp) -> None:
    owner = await create_user(rapp.factory, "owner")
    stranger = await create_user(rapp.factory, "stranger")
    tree = await seed_tree(rapp, owner.id)
    client = await rapp.login(stranger)
    response = await download(client, tree.runs["top"], tree.files["top"])
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "RUN_NOT_FOUND"
    assert rapp.app.state.storage.signed == []


@pytest.mark.parametrize("purged", [False, True])
async def test_expired_files_are_gone(rapp: RuntimeTestApp, purged: bool) -> None:
    owner = await create_user(rapp.factory, "owner")
    tree = await seed_tree(rapp, owner.id)
    now = datetime.now(UTC)
    # 对象提前删掉了（purged_at 有值）的，没到期也不能下
    changed = {"purged_at": now} if purged else {"expires_at": now - timedelta(seconds=1)}
    async with rapp.factory() as session:
        row = run_file(uuid.UUID(tree.runs["top"]), "old.pdf", **changed)
        session.add(row)
        await session.commit()
        file_id = row.id
    client = await rapp.login(owner)
    response = await download(client, tree.runs["top"], file_id)
    assert response.status_code == HTTPStatus.GONE
    assert response.json()["code"] == "RUN_FILE_EXPIRED"
    assert rapp.app.state.storage.signed == []
