"""文件布局、清单引用的文件，以及检查通过以后读出来的内容（docs/design/store-v1.md 3.1–3.4）。"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from app.packages import rules
from tests.support import packages as samples
from tests.support.package_rules import Item, build_zip, package_items, package_zip
from tests.support.rule_images import png
from tests.support.rule_issues import package_issues
from tests.support.rule_office import office_file

pytestmark = pytest.mark.unit

SKILL = "skills/douyin-publisher"
SKILL_NAME = ("MANIFEST_INVALID", "manifest.json#/skill/name")


# ---------------------------------------------------------------- 根目录


def test_optional_root_files() -> None:
    files = [Item(name, b"text") for name in ("README.md", "LICENSE", "LICENSE.md", "LICENSE.txt")]
    icon = Item("icon.png", png(8))
    for kind in ("function", "skill"):
        assert package_issues(package_zip(kind, *files, icon)) == []


@pytest.mark.parametrize(
    ("path", "shown"),
    [
        ("setup.py", "setup.py"),
        ("NOTICE", "NOTICE"),
        ("readme.txt", "readme.txt"),
        ("Icon.png", "Icon.png"),
        ("logo.png", "logo.png"),
        ("requirements.lock", "requirements.lock"),
        (".sigstore.json", ".sigstore.json"),
        (".DS_Store", ".DS_Store"),
        (".git/config", ".git"),
        ("__MACOSX/src/._a.py", "__MACOSX"),
        ("docs/", "docs"),
        ("README.md/a.txt", "README.md"),
        ("lib/native.so", "lib"),
    ],
)
def test_unexpected_root_entries(path: str, shown: str) -> None:
    """多出来的只报一处，不再查里面的文件。"""
    content = b"" if path.endswith("/") else b"\x7fELF"
    issues = package_issues(package_zip("function", Item(path, content)))
    assert issues == [("PACKAGE_UNEXPECTED_FILE", shown)]


def test_root_files_must_be_utf8() -> None:
    for name in ("README.md", "LICENSE"):
        issues = package_issues(package_zip("function", Item(name, b"\xff")))
        assert issues == [("PACKAGE_TEXT_NOT_UTF8", name)]


def test_skill_package_with_source_directory() -> None:
    issues = package_issues(package_zip("skill", Item("src/a.py"), Item("src/b.so")))
    assert issues == [("PACKAGE_UNEXPECTED_FILE", "src")]


def test_file_named_like_the_directory() -> None:
    items = [Item("manifest.json", package_items("function")[0].content), Item("src", b"text")]
    assert package_issues(build_zip(items)) == [
        ("PACKAGE_UNEXPECTED_FILE", "src"),
        ("PACKAGE_FILE_MISSING", "src/text_tools/count.py"),
    ]


def test_unknown_type_accepts_both_directories() -> None:
    """类型读不出来时，两种包的目录都不算多余，里面的文件照样查。"""
    for kind, path in (("function", "src/a.so"), ("skill", f"{SKILL}/a.so")):
        issues = package_issues(package_zip(kind, Item(path), type="plugin"))
        assert issues == [
            ("MANIFEST_INVALID", "manifest.json#/type"),
            ("PACKAGE_FILE_TYPE_NOT_ALLOWED", path),
        ]


@pytest.mark.parametrize("raw", [b"not json", b"\xff", b"[]", b""])
def test_unreadable_manifest_does_not_hide_other_problems(raw: bytes) -> None:
    issues = package_issues(package_zip("function", Item("manifest.json", raw), Item("src/a.so")))
    assert issues == [
        ("MANIFEST_INVALID", "manifest.json#"),
        ("PACKAGE_FILE_TYPE_NOT_ALLOWED", "src/a.so"),
    ]


# ---------------------------------------------------------------- 函数包


def test_entry_module_can_be_a_package() -> None:
    items = [Item("src/text_tools/count/__init__.py")]
    data = package_zip("function", *items, without=["src/text_tools/count.py"])
    assert package_issues(data) == []


def test_every_entry_is_checked() -> None:
    operation = _first_operation()
    operations = [
        operation,
        operation | {"name": "second", "entry": "text_tools.missing:run"},
        operation | {"name": "third", "entry": "top:run"},
        operation | {"name": "fourth", "entry": "top"},
    ]
    assert package_issues(package_zip("function", operations=operations)) == [
        ("MANIFEST_INVALID", "manifest.json#/operations/3/entry"),
        ("PACKAGE_FILE_MISSING", "src/text_tools/missing.py"),
        ("PACKAGE_FILE_MISSING", "src/top.py"),
    ]


def _first_operation() -> dict[str, Any]:
    package = rules.inspect_package(package_zip("function"))
    operation: dict[str, Any] = package.facts.manifest["operations"][0]
    return operation


# ---------------------------------------------------------------- 技能包


@pytest.mark.parametrize(
    "extra", ["skills/other/SKILL.md", "skills/other/", "skills/README.md"], ids=str
)
def test_exactly_one_skill_directory(extra: str) -> None:
    issues = package_issues(package_zip("skill", Item(extra, b"")))
    assert issues == [("PACKAGE_UNEXPECTED_FILE", "skills")]


def test_no_skill_directory() -> None:
    manifest = package_items("skill")[0]
    assert package_issues(build_zip([manifest, Item("skills/")])) == [
        ("PACKAGE_UNEXPECTED_FILE", "skills")
    ]
    assert package_issues(build_zip([manifest])) == [("PACKAGE_FILE_MISSING", f"{SKILL}/SKILL.md")]


def test_no_skill_directory_and_no_name() -> None:
    items = package_items("skill", skill={"scripts": []})[:1]
    assert package_issues(build_zip(items)) == [SKILL_NAME, ("PACKAGE_FILE_MISSING", "skills")]


def test_directory_name_differs() -> None:
    """目录名、skill.name、SKILL.md 里的 name 和包名四者相同，脚本按实际的目录找。"""
    items = [
        Item(item.raw_name.replace(b"douyin-publisher", b"other-skill"), item.content)
        for item in package_items("skill")
    ]
    assert set(package_issues(build_zip(items))) == {
        SKILL_NAME,
        ("SKILL_INVALID", "skills/other-skill/SKILL.md"),
    }


def test_skill_md_missing() -> None:
    data = package_zip("skill", without=[f"{SKILL}/SKILL.md"])
    assert package_issues(data) == [("PACKAGE_FILE_MISSING", f"{SKILL}/SKILL.md")]
    lowercase = package_zip("skill", Item(f"{SKILL}/skill.md"), without=[f"{SKILL}/SKILL.md"])
    assert package_issues(lowercase) == [("PACKAGE_FILE_MISSING", f"{SKILL}/SKILL.md")]


def test_skill_md_problems_are_reported_once() -> None:
    path = f"{SKILL}/SKILL.md"
    data = package_zip("skill", Item(path, b"\xff\xfe"))
    assert package_issues(data) == [("PACKAGE_TEXT_NOT_UTF8", path)]


def test_unlisted_scripts_are_allowed() -> None:
    assert package_issues(package_zip("skill", Item(f"{SKILL}/scripts/helpers/net.py"))) == []


# ---------------------------------------------------------------- 检查通过以后


def test_inspected_function_package() -> None:
    icon = png(8)
    data = package_zip(
        "function", Item("README.md", "# 说明\r\n".encode()), Item("icon.png", icon), Item("src/")
    )
    package = rules.inspect_package(data)
    assert package.sha256 == hashlib.sha256(data).hexdigest()
    assert package.size == len(data)
    assert package.identity == rules.PackageIdentity(
        "com.example/text-tools", "1.0.0", "function", "文本工具", "统计字数、拆分段落"
    )
    assert (package.identity.namespace, package.identity.name) == ("com.example", "text-tools")
    assert package.facts.risk == "L0"
    assert package.readme == "# 说明\r\n"
    assert package.icon == icon
    assert package.skill is None
    assert [(file.path, file.is_text) for file in package.files] == [
        ("README.md", True),
        ("icon.png", False),
        ("manifest.json", True),
        ("src/text_tools/__init__.py", True),
        ("src/text_tools/count.py", True),
    ]


def test_inspected_skill_package() -> None:
    package = rules.inspect_package(package_zip("skill"))
    assert package.skill is not None
    assert package.skill.name == "douyin-publisher"
    assert (package.readme, package.icon) == (None, None)
    assert package.facts.risk == "L2"


def test_reading_functions_agree() -> None:
    """列文件、一次读全部、逐个读，和完整检查的结果一致。"""
    data = package_zip(
        "skill",
        Item("icon.png", png(8)),
        Item("LICENSE", b"MIT"),
        Item(f"{SKILL}/assets/数据.docx", office_file(".docx")),
        Item(f"{SKILL}/assets/"),
    )
    package = rules.inspect_package(data)
    contents = rules.read_package_files(data)
    assert rules.list_package_files(data) == package.files
    assert list(contents) == [file.path for file in package.files]
    assert contents == {path: rules.read_package_file(data, path) for path in contents}
    assert [len(content) for content in contents.values()] == [file.size for file in package.files]
    assert rules.read_identity(data) == package.identity


@pytest.mark.parametrize("path", ["", "missing.txt", "skills", "skills/", "MANIFEST.JSON", "\x00"])
def test_reading_a_file_that_is_not_there(path: str) -> None:
    assert rules.read_package_file(package_zip("skill", Item("skills/")), path) is None


def test_sample_packages_used_by_other_tests() -> None:
    assert package_issues(samples.function_package()) == []
    assert package_issues(samples.skill_package()) == []


# ---------------------------------------------------------------- 上传时只读标识


def test_read_identity_ignores_everything_else() -> None:
    data = package_zip("function", Item("a.exe"), license=None, platform=1, extra=[], operations={})
    assert rules.read_identity(data).package_id == "com.example/text-tools"


@pytest.mark.parametrize(
    ("fields", "names"),
    [
        ({"id": "Com.Example/x"}, ["id"]),
        ({"id": f"com.{'a' * 60}.{'b' * 60}/x"}, ["id"]),
        ({"version": "1"}, ["version"]),
        ({"type": "plugin"}, ["type"]),
        ({"displayName": " x"}, ["displayName"]),
        ({"summary": "a\u200bb"}, ["summary"]),
        ({"summary": None, "version": 1}, ["version", "summary"]),
    ],
)
def test_read_identity_checks_its_own_fields(fields: dict[str, Any], names: list[str]) -> None:
    with pytest.raises(rules.PackageRejected) as caught:
        rules.read_identity(package_zip("function", **fields))
    found = {(issue.code.value, issue.path) for issue in caught.value.issues}
    assert found == {("MANIFEST_INVALID", f"manifest.json#/{name}") for name in names}


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        (None, ("PACKAGE_FILE_MISSING", "manifest.json")),
        (Item("manifest.json", b" " * 65_537), ("PACKAGE_TOO_LARGE", "manifest.json")),
        (Item("manifest.json", b" " * 65_536), ("PACKAGE_TOO_LARGE", "manifest.json")),
        (Item("manifest.json", b"[1]"), ("MANIFEST_INVALID", "manifest.json#")),
    ],
)
def test_read_identity_without_a_usable_manifest(
    manifest: Item | None, expected: tuple[str, str]
) -> None:
    data = build_zip([] if manifest is None else [manifest])
    with pytest.raises(rules.PackageRejected) as caught:
        rules.read_identity(data)
    assert [(issue.code.value, issue.path) for issue in caught.value.issues] == [expected]
