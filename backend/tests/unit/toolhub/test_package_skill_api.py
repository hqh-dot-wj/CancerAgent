"""技能工具的说明和文件（不连数据库，docs/design/store-v1.md 7.7、12.2）。

GET /tools/{id}/skill 给 SKILL.md 和文件列表；GET /tools/{id}/skill/file 给一个文件的内容：路径相对
技能目录，要和列表里的一字不差；文本最多 256 KiB，二进制只有大小。
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import AsyncIterator
from http import HTTPStatus

import httpx
import pytest

from app.core.config import Settings
from app.toolhub.admin.package_skills import TEXT_MAX_BYTES
from app.toolhub.tables import InstalledToolTable
from tests.helpers.agentpkg import function_package, png_icon, skill_md, skill_package
from tests.helpers.toolhub_admin_seed import make_tool
from tests.helpers.toolhub_package_app import TOOLS, PackageScene, package_scene

pytestmark = pytest.mark.unit

ROOT = "skills/douyin-publisher"
CHARACTER_BYTES = 3  # 常用汉字的 UTF-8 长度
FIRST_CHARACTER, LAST_CHARACTER = 0x4E00, 0x9FA5


@pytest.fixture
async def scene(test_settings: Settings) -> AsyncIterator[PackageScene]:
    async with package_scene(test_settings) as built:
        yield built


def _text(length: int, first: int = FIRST_CHARACTER, last: int = LAST_CHARACTER) -> str:
    """每次都一样、看不出规律的文字：重复的文字压缩得太厉害，会被当成压缩炸弹拒绝。"""
    numbers = struct.unpack(f">{length}H", hashlib.shake_256(b"text").digest(2 * length))
    return "".join(chr(first + number % (last - first + 1)) for number in numbers)


async def _file(scene: PackageScene, tool: InstalledToolTable, path: str) -> httpx.Response:
    url = f"{TOOLS}/{tool.id}/skill/file"
    return await scene.admin.client.get(url, params={"path": path})


async def test_the_instructions_and_the_file_list(scene: PackageScene) -> None:
    text = skill_md("douyin-publisher", license="Apache-2.0", compatibility="需要联网")
    package = skill_package(
        files={
            f"{ROOT}/SKILL.md": text,
            f"{ROOT}/assets/cover.png": png_icon(),
            "README.md": "说明",
        }
    )
    tool = scene.seed(package).tool

    response = await scene.admin.client.get(f"{TOOLS}/{tool.id}/skill")

    assert response.status_code == HTTPStatus.OK, response.text
    out = response.json()
    assert (out["name"], out["description"]) == ("douyin-publisher", "发布视频作品时使用")
    assert (out["license"], out["compatibility"], out["allowed_tools"]) == (
        "Apache-2.0",
        "需要联网",
        None,
    )
    assert out["body"].startswith("# 用法")
    assert [(item["path"], item["is_text"]) for item in out["files"]] == [
        ("SKILL.md", True),
        ("assets/cover.png", False),
        ("references/api.md", True),
        ("scripts/check_video.py", True),
        ("scripts/publish.py", True),
    ]
    assert out["files"][0]["size"] == len(text.encode())


async def test_a_text_file_is_given_as_it_is(scene: PackageScene) -> None:
    """首尾的空白也在。"""
    text = "  缩进的第一行\n\n最后一行\n\n"
    tool = scene.seed(skill_package(files={f"{ROOT}/references/api.md": text})).tool
    response = await _file(scene, tool, "references/api.md")
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json() == {
        "path": "references/api.md",
        "size": len(text.encode()),
        "is_text": True,
        "text": text,
        "truncated": False,
    }


async def test_long_text_is_cut_between_characters(scene: PackageScene) -> None:
    """每个字 3 个字节，256 KiB 正好切在一个字中间：半个字不给。"""
    whole = TEXT_MAX_BYTES // CHARACTER_BYTES
    assert TEXT_MAX_BYTES % CHARACTER_BYTES
    text = _text(whole + 10)
    tool = scene.seed(skill_package(files={f"{ROOT}/references/long.md": text})).tool

    out = (await _file(scene, tool, "references/long.md")).json()

    assert (out["size"], out["truncated"]) == (len(text.encode()), True)
    assert out["text"] == text[:whole]


async def test_text_of_exactly_the_limit_is_complete(scene: PackageScene) -> None:
    text = _text(TEXT_MAX_BYTES, ord("a"), ord("z"))
    tool = scene.seed(skill_package(files={f"{ROOT}/references/long.md": text})).tool
    out = (await _file(scene, tool, "references/long.md")).json()
    assert (out["text"] == text, out["truncated"]) == (True, False)


async def test_a_binary_file_has_only_its_size(scene: PackageScene) -> None:
    """不用读制品。"""
    icon = png_icon()
    tool = scene.seed(skill_package(files={f"{ROOT}/assets/cover.png": icon})).tool
    scene.ports.archives.objects.clear()
    out = (await _file(scene, tool, "assets/cover.png")).json()
    assert out == {
        "path": "assets/cover.png",
        "size": len(icon),
        "is_text": False,
        "text": None,
        "truncated": False,
    }


@pytest.mark.parametrize(
    "path",
    [
        "references/missing.md",
        "references",
        "./references/api.md",
        "references/../references/api.md",
        f"{ROOT}/references/api.md",
        "../../manifest.json",
        "manifest.json",
    ],
)
async def test_only_listed_paths(scene: PackageScene, path: str) -> None:
    tool = scene.seed(skill_package()).tool
    response = await _file(scene, tool, path)
    assert (response.status_code, response.json()["code"]) == (404, "PACKAGE_FILE_NOT_FOUND")


async def test_the_current_version_is_shown(scene: PackageScene) -> None:
    old = skill_package("1.0.0", files={f"{ROOT}/references/api.md": "旧的\n"})
    new = skill_package("1.1.0", files={f"{ROOT}/references/api.md": "新的\n"})
    tool = scene.seed(new).tool
    scene.keep(tool, old)
    assert (await _file(scene, tool, "references/api.md")).json()["text"] == "新的\n"
    await scene.activate(tool.id, old)
    assert (await _file(scene, tool, "references/api.md")).json()["text"] == "旧的\n"


async def test_the_archive_cannot_be_read(scene: PackageScene) -> None:
    """说明和列表在库里，照样能看；看文件的内容 503。"""
    tool = scene.seed(skill_package()).tool
    scene.ports.archives.objects.clear()
    listed = await scene.admin.client.get(f"{TOOLS}/{tool.id}/skill")
    response = await _file(scene, tool, "SKILL.md")
    assert listed.status_code == HTTPStatus.OK
    assert (response.status_code, response.json()["code"]) == (503, "PACKAGE_ARCHIVE_UNAVAILABLE")


async def test_only_skills_have_files(scene: PackageScene) -> None:
    function = scene.seed(function_package()).tool
    manual = make_tool()
    scene.memory.add_tool(manual)
    client = scene.admin.client
    for tool in (function, manual):
        listed = await client.get(f"{TOOLS}/{tool.id}/skill")
        content = await _file(scene, tool, "SKILL.md")
        for response in (listed, content):
            assert (response.status_code, response.json()["code"]) == (409, "TOOL_TYPE_MISMATCH")
    assert (await client.get(f"{TOOLS}/tool_missing/skill")).json()["code"] == "TOOL_NOT_FOUND"
