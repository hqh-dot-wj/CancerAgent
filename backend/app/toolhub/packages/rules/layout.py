"""文件布局（docs/design/store-v1.md 3.1、3.3、3.4）：根目录里该有什么，清单里写的文件在不在。"""

from __future__ import annotations

from .content import ICON_PATH, README_PATH, SKILL_MD_NAME, SKILLS_DIRECTORY
from .issues import MANIFEST_PATH, IssueCode, IssueLog
from .paths import PackageTree
from .structure import CheckedManifest

SOURCE_DIRECTORY = "src"
ROOT_FILES = frozenset(
    {MANIFEST_PATH, README_PATH, ICON_PATH, "LICENSE", "LICENSE.md", "LICENSE.txt"}
)
_DIRECTORIES = {"function": SOURCE_DIRECTORY, "skill": SKILLS_DIRECTORY}


def check_root(tree: PackageTree, package_type: str | None, log: IssueLog) -> frozenset[str]:
    """根目录里多出来的各报一处，返回该有的名字。类型读不出来时，两种包的目录都算该有的。"""
    allowed = {
        directory
        for name, directory in _DIRECTORIES.items()
        if package_type in (None, name) and directory in tree.directories
    }
    allowed.update(ROOT_FILES.intersection(tree.files))
    for name in tree.children(""):
        if name not in allowed:
            log.add(IssueCode.PACKAGE_UNEXPECTED_FILE, name, "根目录下不能有这一项")
    return frozenset(allowed)


def require_file(tree: PackageTree, path: str, message: str, log: IssueLog) -> None:
    if not tree.has_file(path):
        log.add(IssueCode.PACKAGE_FILE_MISSING, path, message)


def check_modules(tree: PackageTree, manifest: CheckedManifest, log: IssueLog) -> None:
    """函数包：每个操作的入口模块要在 src/ 下，可以是单个文件，也可以是包。"""
    for index, _ in manifest.each("operations"):
        entry = manifest.at("operations", index, "entry")
        if entry is None:
            continue
        module = f"{SOURCE_DIRECTORY}/{entry.partition(':')[0].replace('.', '/')}"
        if not tree.has_file(f"{module}/__init__.py"):
            require_file(tree, f"{module}.py", "entry 指向的模块不在包里", log)


def check_skill(tree: PackageTree, manifest: CheckedManifest, log: IssueLog) -> str | None:
    """技能包：skills/ 下恰好一个目录，里面有 SKILL.md 和清单里写的脚本。返回这个目录的名字。"""
    name = manifest.at("skill", "name")
    if SKILLS_DIRECTORY not in tree.directories:
        path = SKILLS_DIRECTORY if name is None else skill_md_path(name)
        require_file(tree, path, "没有技能目录", log)
        return None
    found = tree.children(SKILLS_DIRECTORY)
    if len(found) != 1 or f"{SKILLS_DIRECTORY}/{found[0]}" not in tree.directories:
        message = "skills/ 下要恰好有一个技能目录"
        log.add(IssueCode.PACKAGE_UNEXPECTED_FILE, SKILLS_DIRECTORY, message)
        return None
    directory = found[0]
    if name not in (None, directory):
        log.add_manifest("/skill/name", f"要和目录名 {directory} 相同")
    require_file(tree, skill_md_path(directory), "没有 SKILL.md", log)
    for index, _ in manifest.each("skill", "scripts"):
        script = manifest.at("skill", "scripts", index, "path")
        if script is not None:
            path = f"{SKILLS_DIRECTORY}/{directory}/{script}"
            require_file(tree, path, "清单里的脚本不在包里", log)
    return directory


def skill_md_path(directory: str) -> str:
    return f"{SKILLS_DIRECTORY}/{directory}/{SKILL_MD_NAME}"
