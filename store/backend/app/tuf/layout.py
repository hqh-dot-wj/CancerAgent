"""公开桶里的路径和响应头（docs/design/store-v1.md 5.2）。

TUF 的目标路径不带哈希，如 catalog/v1/index.json；公开桶里的键带，如
targets/catalog/v1/{sha256}.index.json。timestamp.json 是唯一会被覆盖的文件，只让 CDN 缓存 60 秒，
其余文件的内容不会变，可以一直缓存。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.enums import TufRole

METADATA_PREFIX = "metadata/"
PACKAGE_FILES_PREFIX = "targets/packages/"
CATALOG_PATH = "catalog/v1/index.json"
REVOCATIONS_PATH = "revocations/v1/index.json"
TIMESTAMP_KEY = f"{METADATA_PREFIX}timestamp.json"

IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
TIMESTAMP_CACHE = "public, max-age=60"

JSON_TYPE = "application/json"
PACKAGE_TYPE = "application/octet-stream"
README_TYPE = "text/markdown; charset=utf-8"
ICON_TYPE = "image/png"


@dataclass(frozen=True, slots=True)
class PackagePaths:
    """一个版本的三个目标路径。README、图标不一定有。"""

    artifact: str
    readme: str
    icon: str


def package_directory(package_id: str, version: str) -> str:
    return f"packages/{package_id}/{version}"


def package_paths(package_id: str, version: str) -> PackagePaths:
    directory = package_directory(package_id, version)
    name = package_id.rpartition("/")[2]
    return PackagePaths(
        artifact=f"{directory}/{name}-{version}.agentpkg",
        readme=f"{directory}/README.md",
        icon=f"{directory}/icon.png",
    )


def target_key(path: str, sha256: str) -> str:
    """目标文件在公开桶里的键（consistent snapshot 的写法：文件名前面加哈希）。"""
    directory, _, name = path.rpartition("/")
    return f"targets/{directory}/{sha256}.{name}"


def metadata_key(role: TufRole, version: int) -> str:
    if role is TufRole.TIMESTAMP:
        return TIMESTAMP_KEY
    return f"{METADATA_PREFIX}{version}.{role.value}.json"
