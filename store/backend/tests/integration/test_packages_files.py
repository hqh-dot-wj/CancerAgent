"""看包里的文件，和上一个已发布版本比（docs/design/store-v1.md 4.7）。"""

from __future__ import annotations

import hashlib
from itertools import batched
from typing import Any

import httpx
import pytest

from app.enums import VersionStatus
from app.packages.diffs import COMPARE_MAX_LINES
from app.packages.files import TEXT_MAX_BYTES
from app.packages.tables import PackageTable, PackageVersionTable
from tests.conftest import StoreApi
from tests.support.packages import FUNCTION_ID, function_package
from tests.support.stage import Stage, set_stage
from tests.support.storage import MemoryStorage
from tests.support.versions import add_package, add_version, permission_summary

pytestmark = pytest.mark.integration
README = "README.md"
SOURCE = "src/echo_tool/main.py"
DATA = "src/echo_tool/data.txt"
# 一个 PNG 文件头，只用来当「不是文本」的文件
PICTURE = b"\x89PNG\r\n\x1a\n" + bytes(range(24))


class Shelf:
    """往 com.example/echo-tool 里放版本，制品真的存进对象存储；owner 去看。"""

    def __init__(self, stage: Stage, storage: MemoryStorage) -> None:
        self.stage = stage
        self.storage = storage

    async def put(
        self,
        version: str,
        status: VersionStatus = VersionStatus.PUBLISHED,
        files: dict[str, str | bytes] | None = None,
        **columns: Any,
    ) -> PackageVersionTable:
        """files 会替换包里默认的同名文件。"""
        artifact = (self.storage, function_package(extra=files))
        async with self.stage.api.db() as session, session.begin():
            package = await session.get(PackageTable, FUNCTION_ID)
            if package is None:
                package = await add_package(session, self.stage.publisher)
            return await add_version(
                session, package, version, status, artifact=artifact, **columns
            )

    async def get(self, version: str, what: str, **params: str) -> httpx.Response:
        url = f"/packages/{FUNCTION_ID}/versions/{version}/{what}"
        return await self.stage.owner.http.get(url, params=params)

    async def read(self, version: str, what: str, **params: str) -> Any:
        response = await self.get(version, what, **params)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture
async def shelf(api: StoreApi, storage: MemoryStorage) -> Shelf:
    return Shelf(await set_stage(api), storage)


def _words(lines: int, seed: str) -> str:
    """每行都不一样，也不好压缩：压缩比太高的文件不收。"""
    return "".join(
        f"{hashlib.sha256(f'{seed}{number}'.encode()).hexdigest()}\n" for number in range(lines)
    )


def _chinese(count: int) -> str:
    """count 个汉字，看起来是乱的，每次都一样。"""
    noise = hashlib.shake_256(b"test").digest(2 * count)
    return "".join(
        chr(0x4E00 + high * 32 + low % 32) for high, low in batched(noise, 2, strict=True)
    )


async def test_files_are_listed_with_size_and_kind(shelf: Shelf) -> None:
    await shelf.put("1.0.0", files={"icon.png": PICTURE, README: "# 回声\n"})
    files = {item["path"]: item for item in await shelf.read("1.0.0", "files")}
    assert list(files) == [
        README,
        "icon.png",
        "manifest.json",
        "src/echo_tool/__init__.py",
        SOURCE,
    ]
    assert files[README] == {"path": README, "size": len("# 回声\n".encode()), "is_text": True}
    assert files["icon.png"] == {"path": "icon.png", "size": len(PICTURE), "is_text": False}


async def test_text_is_returned_as_is_and_binary_is_not_returned(shelf: Shelf) -> None:
    """内容原样当作字符串给出去，标签、换行都不动。"""
    text = "<script>alert(1)</script>\r\n第二行"
    await shelf.put("1.0.0", files={README: text, "icon.png": PICTURE})
    assert await shelf.read("1.0.0", "file", path=README) == {
        "path": README,
        "size": len(text.encode()),
        "is_text": True,
        "text": text,
        "truncated": False,
    }
    assert await shelf.read("1.0.0", "file", path="icon.png") == {
        "path": "icon.png",
        "size": len(PICTURE),
        "is_text": False,
        "text": None,
        "truncated": False,
    }


@pytest.mark.parametrize("path", ["missing.md", "readme.md", "src", "src/", f"../{README}", ""])
async def test_only_exact_paths_are_found(shelf: Shelf, path: str) -> None:
    await shelf.put("0.9.0")
    await shelf.put("1.0.0")
    for what in ("file", "diff"):
        response = await shelf.get("1.0.0", what, path=path)
        assert (response.status_code, response.json()["code"]) == (404, "FILE_NOT_FOUND")


async def test_long_text_is_cut_between_characters(shelf: Shelf) -> None:
    """1 MiB 处正好在一个字的中间：这个字整个不要，前面的一字不差。"""
    text = "ab" + _chinese(TEXT_MAX_BYTES // 2)
    await shelf.put("1.0.0", files={DATA: text})
    content = await shelf.read("1.0.0", "file", path=DATA)
    assert (content["size"], content["truncated"]) == (len(text.encode()), True)
    assert content["text"] == text[: len(content["text"])]
    # 开头两个字节，后面三个字节一个字，最后剩两个字节凑不成字
    assert len(content["text"].encode()) == TEXT_MAX_BYTES - 2
    # 审核时要能看完
    whole = await shelf.read("1.0.0", "file", path=DATA, full="true")
    assert (whole["text"], whole["truncated"]) == (text, False)


@pytest.mark.parametrize(
    ("status", "inspected", "code"),
    [
        (VersionStatus.CHECKING, False, 409),
        # 重新检查还没跑完，上次的结果不算
        (VersionStatus.CHECKING, True, 409),
        (VersionStatus.REJECTED, False, 409),
        # 结构没问题、别的检查没过或者被驳回的，照样能看
        (VersionStatus.REJECTED, True, 200),
        (VersionStatus.IN_REVIEW, True, 200),
        (VersionStatus.REVOKED, True, 200),
    ],
)
async def test_files_can_be_read_only_after_the_structure_check(
    shelf: Shelf, status: VersionStatus, inspected: bool, code: int
) -> None:
    await shelf.put("0.9.0")
    await shelf.put("1.0.0", status, inspected=inspected)
    for what, params in (
        ("files", {}),
        ("file", {"path": README}),
        ("changes", {}),
        ("diff", {"path": README}),
    ):
        response = await shelf.get("1.0.0", what, **params)
        assert response.status_code == code, what
        if code != 200:
            assert response.json()["code"] == "PACKAGE_NOT_INSPECTED"


async def test_base_is_the_highest_earlier_release(shelf: Shelf) -> None:
    """已撤回的也算；没发布过的、吊销了的、版本号更高的都不算。预发布版本低于正式版。"""
    await shelf.put("1.1.0")
    await shelf.put("1.2.0", VersionStatus.REVOKED)
    await shelf.put("1.3.0", VersionStatus.REJECTED, inspected=True)
    await shelf.put("1.10.0-rc.1", VersionStatus.WITHDRAWN)
    await shelf.put("1.9.0")
    await shelf.put("2.0.0")
    await shelf.put("1.10.0", VersionStatus.IN_REVIEW)
    assert (await shelf.read("1.10.0", "changes"))["base_version"] == "1.10.0-rc.1"
    assert (await shelf.read("1.10.0-rc.1", "changes"))["base_version"] == "1.9.0"
    assert (await shelf.read("1.9.0", "changes"))["base_version"] == "1.1.0"
    assert (await shelf.read("1.9.0", "diff", path=README))["base_version"] == "1.1.0"


async def test_first_release_has_nothing_to_compare_with(shelf: Shelf) -> None:
    await shelf.put("1.0.0", VersionStatus.IN_REVIEW)
    assert await shelf.read("1.0.0", "changes") == {
        "base_version": None,
        "permissions": [],
        "files": [],
    }
    response = await shelf.get("1.0.0", "diff", path=README)
    assert (response.status_code, response.json()["code"]) == (404, "NO_BASE_VERSION")


async def test_changes_list_files_and_permissions(shelf: Shelf) -> None:
    """大小没变、内容变了的也列出来；没变的不列。"""
    await shelf.put("1.0.0", files={README: "旧说明", DATA: "x"})
    await shelf.put(
        "1.1.0",
        VersionStatus.IN_REVIEW,
        files={README: "新说明", "icon.png": PICTURE},
        permissions=permission_summary(risk="L1", network=["api.example.test"]),
    )
    changes = await shelf.read("1.1.0", "changes")
    size = len("旧说明".encode())
    assert changes["files"] == [
        {
            "path": README,
            "change": "modified",
            "is_text": True,
            "before_size": size,
            "after_size": size,
        },
        {
            "path": "icon.png",
            "change": "added",
            "is_text": False,
            "before_size": None,
            "after_size": len(PICTURE),
        },
        {
            "path": DATA,
            "change": "removed",
            "is_text": True,
            "before_size": 1,
            "after_size": None,
        },
    ]
    assert [(item["kind"], item["change"], item["name"]) for item in changes["permissions"]] == [
        ("risk", "changed", None),
        ("network", "added", "api.example.test"),
    ]
    risk = changes["permissions"][0]
    assert (risk["before"], risk["after"], risk["expanded"]) == ("L0", "L1", True)


async def test_diff_shows_changed_lines(shelf: Shelf) -> None:
    await shelf.put("1.0.0", files={README: "一\n二\n三\n", DATA: "去掉\n"})
    await shelf.put("1.1.0", files={README: "一\n贰\n三\n", "src/new.py": "x = 1\n"})
    diff = await shelf.read("1.1.0", "diff", path=README)
    assert (diff["path"], diff["base_version"], diff["too_large"]) == (README, "1.0.0", False)
    assert [
        (line["kind"], line["old_line"], line["new_line"], line["text"]) for line in diff["lines"]
    ] == [
        ("context", 1, 1, "一"),
        ("removed", 2, None, "二"),
        ("added", None, 2, "贰"),
        ("context", 3, 3, "三"),
    ]
    # 只有一边有的文件，另一边当作空的
    (added,) = (await shelf.read("1.1.0", "diff", path="src/new.py"))["lines"]
    assert (added["kind"], added["text"]) == ("added", "x = 1")
    (removed,) = (await shelf.read("1.1.0", "diff", path=DATA))["lines"]
    assert (removed["kind"], removed["text"]) == ("removed", "去掉")
    assert (await shelf.read("1.1.0", "diff", path=SOURCE))["lines"] == []


async def test_binary_files_are_not_compared(shelf: Shelf) -> None:
    await shelf.put("1.0.0")
    await shelf.put("1.1.0", files={"icon.png": PICTURE})
    response = await shelf.get("1.1.0", "diff", path="icon.png")
    assert (response.status_code, response.json()["code"]) == (400, "FILE_NOT_TEXT")


@pytest.mark.parametrize("lines", [COMPARE_MAX_LINES, 40_000], ids=["many-lines", "many-bytes"])
async def test_huge_differences_are_not_compared(shelf: Shelf, lines: int) -> None:
    await shelf.put("1.0.0", files={DATA: _words(lines, "旧")})
    await shelf.put("1.1.0", files={DATA: _words(lines, "新")})
    diff = await shelf.read("1.1.0", "diff", path=DATA)
    assert (diff["lines"], diff["too_large"]) == ([], True)
