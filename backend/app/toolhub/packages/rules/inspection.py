"""检查整个包（docs/design/store-v1.md 3.5）：压缩包、清单、SKILL.md 和它们之间的引用。

- 整个包的问题（不是合规的 zip、条目数或合计大小超限）只报那一处，path 为空串；
- 其余的查完全部规则，一起报；
- 每个条目都解开核对一遍校验和，查完就丢，只留后面还要用的几个文件，所以占用的内存有上限。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from .archive import ArchiveEntry
from .container import PackageArchive, size_problem
from .content import (
    ICON_PATH,
    README_PATH,
    ends_with_zip,
    file_problem,
    is_skill_md,
    name_problem,
)
from .icon import icon_problem
from .issues import MANIFEST_PATH, IssueCode, IssueLog, PackageRejected, rejected
from .layout import check_modules, check_root, check_skill, require_file, skill_md_path
from .manifest import PackageFacts, manifest_facts, manifest_identity, read_manifest
from .model import PackageFile, PackageIdentity, SkillDocument
from .office import OfficeRules
from .paths import PackageTree, build_tree
from .skill_md import inspect_skill_md
from .structure import CheckedManifest


@dataclass(frozen=True, slots=True)
class InspectedPackage:
    """合规的包。files 按路径排序，不含目录。"""

    sha256: str
    size: int
    identity: PackageIdentity
    facts: PackageFacts
    files: tuple[PackageFile, ...]
    skill: SkillDocument | None
    readme: str | None
    icon: bytes | None


def inspect_package(data: bytes) -> InspectedPackage:
    """按 3.1–3.5 检查，不合规时抛 PackageRejected。"""
    archive = PackageArchive(data)
    log = IssueLog()
    tree = build_tree(archive.entries, log)
    manifest = _manifest(archive, tree, log)
    package_type = None if manifest is None else manifest.at("type")
    kept = _check_contents(archive, tree, check_root(tree, package_type, log), log)
    skill = _check_references(tree, manifest, kept, log)
    if manifest is None or log:
        raise PackageRejected(log.items())
    readme = kept.get(README_PATH)
    return InspectedPackage(
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
        identity=manifest_identity(manifest),
        facts=manifest_facts(manifest),
        files=archive.files(),
        skill=skill,
        readme=None if readme is None else readme.decode("utf-8"),
        icon=kept.get(ICON_PATH),
    )


def read_identity(data: bytes) -> PackageIdentity:
    """只读清单里标识包的几个字段（上传时用）：检查压缩包的格式和这几个字段，别的不查。

    不合规时抛 PackageRejected。
    """
    archive = PackageArchive(data)
    entry = archive.find(MANIFEST_PATH)
    if entry is None:
        raise rejected(IssueCode.PACKAGE_FILE_MISSING, MANIFEST_PATH, "没有清单")
    log = IssueLog()
    manifest = read_manifest(archive.bounded(entry), log, identity_only=True)
    if manifest is None or log:
        raise PackageRejected(log.items())
    return manifest_identity(manifest)


def read_package_file(data: bytes, path: str) -> bytes | None:
    """读一个文件的内容，没有这个文件时为空。只用于已经检查过的包，仍然按上限读。"""
    archive = PackageArchive(data)
    entry = archive.find(path)
    return None if entry is None else archive.bounded(entry)


def read_package_files(data: bytes) -> dict[str, bytes]:
    """读出全部文件：路径 → 内容，按路径排序，不含目录。文件头只解析一遍。

    只用于已经检查过的包，仍然按单个文件和合计的上限读；结果和逐个调 read_package_file 一致。
    """
    archive = PackageArchive(data)
    entries = sorted(archive.entries, key=lambda entry: entry.name)
    return {entry.name: archive.bounded(entry) for entry in entries if not entry.is_dir}


def list_package_files(data: bytes) -> tuple[PackageFile, ...]:
    """列出全部文件，按路径排序，不含目录。只读文件头，不解压内容。

    只用于已经检查过的包，结果和 inspect_package(data).files 一致。
    """
    return PackageArchive(data).files()


# ---------------------------------------------------------------- 逐项检查


def _manifest(archive: PackageArchive, tree: PackageTree, log: IssueLog) -> CheckedManifest | None:
    """清单要先读：根目录里该有什么，取决于包的类型。太大的留给 _check_contents 报。"""
    entry = tree.files.get(MANIFEST_PATH)
    if entry is None:
        require_file(tree, MANIFEST_PATH, "没有清单", log)
        return None
    return None if size_problem(entry) else read_manifest(archive.content(entry), log)


def _check_contents(
    archive: PackageArchive, tree: PackageTree, roots: frozenset[str], log: IssueLog
) -> dict[str, bytes]:
    """逐个解开、核对校验和，再查内容。返回后面还要用的几个文件，只含没有问题的。

    路径不合规的、在多出来的目录里的，前面已经报过，这里只核对校验和。
    """
    kept = {}
    office = OfficeRules()
    for entry in archive.entries:
        too_large = size_problem(entry)
        content = b"" if too_large else archive.content(entry)
        if entry.name in tree.refused or entry.name.partition("/")[0] not in roots:
            continue
        path = entry.name.removesuffix("/")
        problem = None if too_large else _content_problem(entry, content, office)
        if too_large:
            log.add(IssueCode.PACKAGE_TOO_LARGE, path, too_large)
        elif problem is not None:
            log.add(problem[0], path, problem[1])
        elif path in (README_PATH, ICON_PATH) or is_skill_md(path):
            kept[path] = content
    return kept


def _content_problem(
    entry: ArchiveEntry, content: bytes, office: OfficeRules
) -> tuple[IssueCode, str] | None:
    path = entry.name.removesuffix("/")
    if entry.is_dir:
        problem = name_problem(path)
        return None if problem is None else (IssueCode.PACKAGE_FILE_TYPE_NOT_ALLOWED, problem)
    if path == ICON_PATH:
        problem = "图标后面不能接压缩包" if ends_with_zip(content) else icon_problem(content)
        return None if problem is None else (IssueCode.PACKAGE_ICON_INVALID, problem)
    return None if path == MANIFEST_PATH else file_problem(path, content, office)


def _check_references(
    tree: PackageTree, manifest: CheckedManifest | None, kept: Mapping[str, bytes], log: IssueLog
) -> SkillDocument | None:
    """清单里写的文件在不在，SKILL.md 合不合规。清单读不出类型时不查。"""
    package_type = None if manifest is None else manifest.at("type")
    if manifest is None or package_type is None:
        return None
    if package_type == "function":
        check_modules(tree, manifest, log)
        return None
    directory = check_skill(tree, manifest, log)
    path = "" if directory is None else skill_md_path(directory)
    if directory is None or path not in kept:
        return None
    document, issues = inspect_skill_md(kept[path], directory=directory, path=path)
    log.extend(issues)
    return document
