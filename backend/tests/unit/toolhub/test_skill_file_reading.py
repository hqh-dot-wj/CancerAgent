"""读技能的文件（docs/design/store-v1.md 10.2，app/toolhub/skills/reading.py）。

- 路径：技能目录里的、工作区里的怎么分，各种不对的路径各有各的说明；
- 内容：文本取前 32 KiB，二进制只写类型和大小；工作区里的先脱敏再截断。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.toolhub.executor.redact import MARKER, Redactor, secret_variants
from app.toolhub.skills.errors import SkillArgumentsError
from app.toolhub.skills.media_types import media_type
from app.toolhub.skills.reading import (
    TEXT_MAX_BYTES,
    WINDOW_BYTES,
    archive_path,
    file_view,
    skill_file_problem,
    workspace_file_path,
)
from tests.helpers.toolhub_function_fakes import SECRET_VALUE

pytestmark = pytest.mark.unit

NO_SECRETS = Redactor(())
REDACTOR = Redactor([SECRET_VALUE])
CONTENT: dict[str, Any] = {
    "name": "publisher",
    "files": [{"path": "SKILL.md"}, {"path": "references/接口.md"}],
}


# ---------------------------------------------------------------- 路径


@pytest.mark.parametrize("path", ["SKILL.md", "references/接口.md"])
def test_a_file_of_the_skill_can_be_read(path: str) -> None:
    assert workspace_file_path(path) is None
    assert skill_file_problem(path, CONTENT) is None
    assert archive_path("publisher", path) == f"skills/publisher/{path}"


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("references/none.md", "技能目录里没有文件 'references/none.md'"),
        ("references", "技能目录里没有文件 'references'"),
        ("../other/SKILL.md", "在技能目录之外"),
        ("references/../../x", "在技能目录之外"),
        ("/etc/hosts", "在技能目录之外"),
        ("/workspace", "在技能目录之外"),
        ("", "路径 '' 不合规：不是相对路径"),
        ("references//接口.md", "不合规：有空段、. 或 .."),
        ("./SKILL.md", "不合规：有空段、. 或 .."),
        ("references\\接口.md", "不合规：有反斜杠或盘符"),
        ("a\x00b", "不合规：有控制字符"),
        ("\ud800", "不合规：不能按 UTF-8 编码"),
    ],
)
def test_each_bad_path_says_what_is_wrong(path: str, reason: str) -> None:
    assert reason in (skill_file_problem(path, CONTENT) or "")


def test_a_workspace_path_is_relative_to_the_workspace() -> None:
    assert workspace_file_path("/workspace/outputs/周报.txt") == "outputs/周报.txt"


@pytest.mark.parametrize("inside", ["", "../a.txt", "/a.txt", "a//b", "a\nb"])
def test_a_bad_workspace_path_is_refused(inside: str) -> None:
    with pytest.raises(SkillArgumentsError, match="不合规："):
        workspace_file_path(f"/workspace/{inside}")


# ---------------------------------------------------------------- 内容


def test_a_short_text_is_given_as_it_is() -> None:
    view = file_view("a.md", "# 用法\n".encode(), NO_SECRETS)

    assert (view.text, view.truncated) == ("# 用法\n", False)


def test_a_long_text_is_cut_at_a_whole_character() -> None:
    text = "长" * TEXT_MAX_BYTES

    view = file_view("a.txt", text.encode(), NO_SECRETS)

    assert view.truncated is True
    assert view.text == "长" * (TEXT_MAX_BYTES // 3)
    assert file_view("a.txt", b"x" * TEXT_MAX_BYTES, NO_SECRETS).truncated is False


def test_a_character_cut_by_the_window_is_still_text() -> None:
    """只看开头的 1 MiB：正好切在一个字中间，不能当成二进制文件。"""
    content = b"x" + "长".encode() * (WINDOW_BYTES // 3 + 1)

    view = file_view("a.txt", content, NO_SECRETS)

    assert view.truncated is True
    assert view.text.startswith("x长")


@pytest.mark.parametrize(
    ("path", "content", "shown"),
    [
        ("a.png", b"\x89PNG\r\n", "二进制文件，类型 image/png，大小 6 B"),
        ("data", b"a\x00b", "二进制文件，类型 application/octet-stream，大小 3 B"),
        ("报表.XLSX", b"PK\x03\x04\xff" * 1000, "大小 4.9 KB"),
        ("cut.txt", "长".encode()[:2], "二进制文件，类型 text/plain，大小 2 B"),
    ],
)
def test_a_binary_file_only_shows_its_type_and_size(path: str, content: bytes, shown: str) -> None:
    view = file_view(path, content, NO_SECRETS)

    assert shown in view.text
    assert view.truncated is False


def test_the_type_follows_the_extension() -> None:
    assert media_type("outputs/周报.docx") == (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert media_type("A.CSV") == "text/csv"
    assert media_type("archive.tar.unknown") == media_type(".txt") == "application/octet-stream"


# ---------------------------------------------------------------- 脱敏


def test_secrets_in_a_workspace_file_are_redacted_before_the_cut() -> None:
    before = "x" * (TEXT_MAX_BYTES - 5)

    view = file_view("log.txt", f"{before}{SECRET_VALUE} end".encode(), REDACTOR)

    assert view.truncated is True
    assert SECRET_VALUE[:5] not in view.text


def test_a_secret_at_the_end_of_the_window_is_not_given_out() -> None:
    """窗口的末尾正好切断一个密钥：认不出来，所以留出最长的一种写法那么长，不交出去。"""
    longest = max(map(len, secret_variants(SECRET_VALUE)))

    for kept in (1, 8, len(SECRET_VALUE) - 1):
        opening = "x" * 50 + SECRET_VALUE[:kept]
        shown = REDACTOR.head(opening)
        assert set(shown) <= {"x"}
        assert len(shown) == max(0, len(opening) - longest)


def test_the_head_of_a_text_is_redacted_like_a_whole_one() -> None:
    longest = max(map(len, secret_variants(SECRET_VALUE)))
    tail = "y" * longest

    assert REDACTOR.head(f"a {SECRET_VALUE} b{tail}") == f"a {MARKER} b"
    assert REDACTOR.head(f"a {SECRET_VALUE}{tail[1:]}") == f"a {MARKER}"
    assert NO_SECRETS.head("没有密钥时全给") == "没有密钥时全给"
