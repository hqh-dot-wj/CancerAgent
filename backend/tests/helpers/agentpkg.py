"""测试里现造的包（docs/design/store-v1.md 第 3 节、6.3）：合规的函数包、技能包，和仓库目录里的行。

同样的参数每次造出同样的字节。

    package = function_package("1.1.0", permissions={"network": ["api.example.com"]})
    package.data                      # .agentpkg 的字节
    package.permissions_sha256        # 安装请求要带的摘要值，见 package.install_body()
    session.add_all(catalog_rows(old, package))   # store_package 和 store_package_version

- 清单字段用驼峰名传进去覆盖，传 None 是去掉这一项；files 加文件、改内容，值为 None 是去掉这个文件；
- operation、script 造清单里的一项；没给代码的入口模块和脚本自动补上，把收到的参数原样返回；
- 风险等级和权限摘要按 3.6 在这里另算一遍，不用平台自己的规则模块：两边算得不一样时测试会失败；
- 不合规的包用 build_archive 直接造，或者用 flip_byte 改一个字节。
"""

from __future__ import annotations

import hashlib
import io
import json
import struct
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.utils import utcnow
from app.toolhub.packages.versions import is_prerelease, newest_first
from app.toolhub.store_tables import (
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
)

type FileContent = str | bytes
type Files = Mapping[str, FileContent | None]

FUNCTION_PACKAGE = "com.example/text-tools"
SKILL_PACKAGE = "com.example/douyin-publisher"
PUBLISHER = "example"
PUBLISHER_DISPLAY_NAME = "示例发布者"
PUBLISHED_AT = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)

_MANIFEST = "manifest.json"
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_REGULAR_FILE = 0o100644 << 16
_UNIX = 3
_LOCAL_HEADER_SIZE = 30
_PACKED_SIZE_OFFSET = 18  # 本地文件头里压缩后大小的位置
_NETWORK_MAX = 10  # 超过就是 L3
_DEFAULT_LIMITS = {"timeoutSeconds": 30, "memoryMb": 256}


# ---------------------------------------------------------------- 压缩包


def build_archive(entries: Mapping[str, bytes]) -> bytes:
    """按给定的顺序写进 zip，不检查路径和内容；时间、属性固定。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in entries.items():
            info = zipfile.ZipInfo(path, date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = _REGULAR_FILE
            info.create_system = _UNIX
            archive.writestr(info, content)
    return buffer.getvalue()


def _first_content(data: bytes) -> int:
    """第一个条目（清单）压缩后的内容正中间的位置，从它的本地文件头算。"""
    packed, name_length, extra_length = struct.unpack_from("<I4x2H", data, _PACKED_SIZE_OFFSET)
    return _LOCAL_HEADER_SIZE + name_length + extra_length + packed // 2


def flip_byte(data: bytes, index: int | None = None) -> bytes:
    """改一个字节，默认改清单内容里的：长度不变，sha256 变了，解开时校验和也对不上。"""
    changed = bytearray(data)
    changed[_first_content(data) if index is None else index] ^= 0x01
    return bytes(changed)


def png_icon(edge: int = 8) -> bytes:
    """一张纯色的正方形 PNG（灰度，8 位）。"""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    header = struct.pack(">2I5B", edge, edge, 8, 0, 0, 0, 0)
    rows = (b"\x00" + b"\x7f" * edge) * edge
    chunks = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + chunks


# ---------------------------------------------------------------- 清单里的一项


def operation(
    name: str = "count_words", *, side_effect: bool = False, **fields: Any
) -> dict[str, Any]:
    """函数包的一个操作：一个必填的字符串参数 text。fields 用清单里的驼峰名。"""
    values = {
        "name": name,
        "entry": f"text_tools.{name}:{name}",
        "description": f"{name} 的说明",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        "sideEffect": side_effect,
    }
    return _without_none(values | fields)


def script(
    name: str = "check_video", *, side_effect: bool = False, **fields: Any
) -> dict[str, Any]:
    """技能包的一个脚本。"""
    values = {"name": name, "path": f"scripts/{name}.py", "sideEffect": side_effect}
    return _without_none(values | fields)


def config_schema(**properties: Mapping[str, Any]) -> dict[str, Any]:
    """清单的 config。不给参数时：必填的密钥 api_key、带默认值的 region、可选的整数 limit。"""
    items = properties or {
        "api_key": {"type": "string", "title": "API Key", "x-secret": True},
        "region": {"type": "string", "default": "cn"},
        "limit": {"type": "integer"},
    }
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {key: dict(item) for key, item in items.items()},
    }
    if not properties:
        schema["required"] = ["api_key"]
    return schema


def _without_none(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


# ---------------------------------------------------------------- 权限摘要（3.6）


def _actions(manifest: Mapping[str, Any]) -> list[dict[str, Any]]:
    items = manifest.get("operations") or manifest.get("skill", {}).get("scripts", [])
    actions = [{"name": item["name"], "sideEffect": item.get("sideEffect", True)} for item in items]
    return sorted(actions, key=lambda item: str(item["name"]))


def _risk(network: Sequence[str], actions: Sequence[Mapping[str, Any]], *, subprocess: bool) -> str:
    if subprocess or len(network) > _NETWORK_MAX:
        return "L3"
    if any(item["sideEffect"] for item in actions):
        return "L2"
    return "L1" if network else "L0"


def permission_summary(manifest: Mapping[str, Any]) -> dict[str, Any]:
    declared = manifest.get("permissions", {})
    network = sorted(declared.get("network", []))
    subprocess = declared.get("subprocess", False)
    actions = _actions(manifest)
    properties = manifest.get("config", {}).get("properties", {})
    return {
        "type": manifest["type"],
        "risk": _risk(network, actions, subprocess=subprocess),
        "network": network,
        "subprocess": subprocess,
        "limits": _DEFAULT_LIMITS | declared.get("limits", {}),
        "actions": actions,
        "secrets": sorted(key for key, item in properties.items() if item.get("x-secret")),
        "runtime": sorted(manifest["runtime"].get("requires", [])),
    }


def summary_digest(summary: Mapping[str, Any]) -> str:
    text = json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


# ---------------------------------------------------------------- 造好的包


@dataclass(frozen=True, slots=True)
class SamplePackage:
    """data 是 .agentpkg 的字节；manifest 是清单；files 是包里全部文件，路径到内容。"""

    data: bytes
    manifest: dict[str, Any]
    files: dict[str, bytes]

    @property
    def id(self) -> str:
        return str(self.manifest["id"])

    @property
    def version(self) -> str:
        return str(self.manifest["version"])

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def permissions(self) -> dict[str, Any]:
        return permission_summary(self.manifest)

    @property
    def permissions_sha256(self) -> str:
        return summary_digest(self.permissions)

    @property
    def risk(self) -> str:
        return str(self.permissions["risk"])

    @property
    def target_path(self) -> str:
        """制品在仓库里的目标路径（5.2），不带哈希前缀。"""
        return self.sibling_target(f"{self.id.partition('/')[2]}-{self.version}.agentpkg")

    def sibling_target(self, filename: str) -> str:
        """和制品放在一起的目标文件，如 README.md、icon.png。"""
        return f"packages/{self.id}/{self.version}/{filename}"

    def install_body(self, **fields: Any) -> dict[str, Any]:
        """安装的请求体；升级、切换用 change_body。"""
        return {"package_id": self.id, **self.change_body(), **fields}

    def change_body(self) -> dict[str, Any]:
        return {"version": self.version, "permissions_sha256": self.permissions_sha256}

    def version_row(self, **columns: Any) -> StorePackageVersionTable:
        """目录里的一行，默认是已发布。"""
        values: dict[str, Any] = {
            "package_id": self.id,
            "version": self.version,
            "status": "published",
            "risk": self.risk,
            "permissions": self.permissions,
            "permissions_sha256": self.permissions_sha256,
            "platform": self.manifest["platform"],
            "runtime": list(self.manifest["runtime"].get("requires", [])),
            "target_path": self.target_path,
            "length": self.size,
            "sha256": self.sha256,
            "readme_path": self._optional_target("README.md"),
            "icon_path": self._optional_target("icon.png"),
            "published_at": PUBLISHED_AT,
        }
        return StorePackageVersionTable(**(values | columns))

    def _optional_target(self, filename: str) -> str | None:
        return self.sibling_target(filename) if filename in self.files else None

    def catalog_version(self, **fields: Any) -> dict[str, Any]:
        """catalog/v1/index.json 里的一个版本（5.3）。"""
        values = {
            "version": self.version,
            "status": "published",
            "publishedAt": PUBLISHED_AT.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "platform": self.manifest["platform"],
            "runtime": list(self.manifest["runtime"].get("requires", [])),
            "risk": self.risk,
            "permissions": self.permissions,
            "permissionsSha256": self.permissions_sha256,
            "artifact": self.target_path,
            "readme": self._optional_target("README.md"),
            "icon": self._optional_target("icon.png"),
        }
        return values | fields


def _echo_function(name: str) -> str:
    doc = '    """收到什么返回什么。"""'
    return f'def {name}(**arguments):\n{doc}\n    return {{"result": arguments}}\n'


def _function_files(manifest: Mapping[str, Any]) -> dict[str, FileContent]:
    """每个入口模块一个文件；同一个模块里的几个函数写在一起。"""
    files: dict[str, FileContent] = {}
    for item in manifest.get("operations", []):
        module, _, name = str(item["entry"]).partition(":")
        *packages, leaf = module.split(".")
        for depth in range(1, len(packages) + 1):
            files["/".join(["src", *packages[:depth], "__init__.py"])] = ""
        path = "/".join(["src", *packages, f"{leaf}.py"])
        files[path] = f"{files.get(path, '')}{_echo_function(name)}"
    return files


_SCRIPT = """import json
import sys

print(json.dumps({"args": sys.argv[1:]}, ensure_ascii=False))
"""


def skill_md(name: str, **frontmatter: str) -> str:
    """SKILL.md：name、description 必有，值里不要有要转义的字符。"""
    fields = {"name": name, "description": "发布视频作品时使用"} | frontmatter
    head = "".join(f"{key}: {value}\n" for key, value in fields.items())
    return f"---\n{head}---\n# 用法\n\n先运行 check_video，再运行 publish。\n"


def _skill_files(manifest: Mapping[str, Any]) -> dict[str, FileContent]:
    name = manifest["skill"]["name"]
    files: dict[str, FileContent] = {
        f"skills/{name}/SKILL.md": skill_md(name),
        f"skills/{name}/references/api.md": "# 接口说明\n",
    }
    for item in manifest["skill"].get("scripts", []):
        files[f"skills/{name}/{item['path']}"] = _SCRIPT
    return files


def _package(manifest: dict[str, Any], defaults: Files, files: Files | None) -> SamplePackage:
    contents = {
        path: content.encode() if isinstance(content, str) else content
        for path, content in {**defaults, **(files or {})}.items()
        if content is not None
    }
    raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    entries = {_MANIFEST: raw, **dict(sorted(contents.items()))}
    return SamplePackage(data=build_archive(entries), manifest=manifest, files=entries)


def _manifest(
    package_id: str, version: str, kind: str, fields: Mapping[str, Any]
) -> dict[str, Any]:
    base = {
        "schemaVersion": 1,
        "id": package_id,
        "version": version,
        "type": kind,
        "displayName": "文本工具" if kind == "function" else "抖音作品发布",
        "summary": "统计字数、拆分段落" if kind == "function" else "通过开放平台接口发布视频作品",
        "license": "Apache-2.0",
        "platform": ">=1.0,<2",
        "runtime": {"base": "python-3.13"},
    }
    return _without_none(base | fields)


def function_package(
    version: str = "1.0.0",
    *,
    package_id: str = FUNCTION_PACKAGE,
    files: Files | None = None,
    **fields: Any,
) -> SamplePackage:
    """函数包。默认只有一个没有副作用的操作 count_words，不联网，风险等级 L0。"""
    manifest = _manifest(package_id, version, "function", {"operations": [operation()]} | fields)
    return _package(manifest, _function_files(manifest), files)


def skill_package(
    version: str = "1.0.0",
    *,
    package_id: str = SKILL_PACKAGE,
    scripts: Sequence[Mapping[str, Any]] | None = None,
    files: Files | None = None,
    **fields: Any,
) -> SamplePackage:
    """技能包。默认两个脚本：check_video 没有副作用，publish 有，风险等级 L2。"""
    listed = scripts if scripts is not None else (script(), script("publish", side_effect=True))
    skill = {"name": package_id.partition("/")[2], "scripts": [dict(item) for item in listed]}
    manifest = _manifest(package_id, version, "skill", {"skill": skill} | fields)
    return _package(manifest, _skill_files(manifest), files)


# ---------------------------------------------------------------- 仓库目录


def _latest(rows: Sequence[StorePackageVersionTable]) -> str | None:
    """最新的已发布正式版，同 store_package.latest_version。"""
    listed = [row.version for row in rows if row.status == "published"]
    releases = [version for version in listed if not is_prerelease(version)]
    return newest_first(releases)[0] if releases else None


def catalog_rows(
    *packages: SamplePackage | StorePackageVersionTable, **columns: Any
) -> list[StorePackageTable | StorePackageVersionTable]:
    """一个包的几个版本：一行 store_package，每个版本一行 store_package_version。

    版本可以直接给包，也可以给改过列的 package.version_row(…)；columns 覆盖 store_package 的列。
    """
    rows = [item.version_row() if isinstance(item, SamplePackage) else item for item in packages]
    sample = next((item for item in packages if isinstance(item, SamplePackage)), None)
    values: dict[str, Any] = {
        "id": rows[0].package_id,
        "type": sample.manifest["type"] if sample else "function",
        "display_name": sample.manifest["displayName"] if sample else "文本工具",
        "summary": sample.manifest["summary"] if sample else "统计字数、拆分段落",
        "publisher_name": PUBLISHER,
        "publisher_display_name": PUBLISHER_DISPLAY_NAME,
        "latest_version": _latest(rows),
        "updated_at": PUBLISHED_AT,
    }
    return [StorePackageTable(**(values | columns)), *rows]


def catalog_package(*packages: SamplePackage) -> dict[str, Any]:
    """catalog/v1/index.json 里的一个包，版本都是已发布。"""
    manifest = packages[-1].manifest
    return {
        "id": manifest["id"],
        "type": manifest["type"],
        "displayName": manifest["displayName"],
        "summary": manifest["summary"],
        "publisher": {"name": PUBLISHER, "displayName": PUBLISHER_DISPLAY_NAME},
        "versions": [package.catalog_version() for package in packages],
    }


def sync_state(**columns: Any) -> StoreSyncStateTable:
    """刚同步成功过，元数据一天后过期。"""
    now = utcnow()
    values: dict[str, Any] = {
        "last_attempt_at": now,
        "last_success_at": now,
        "timestamp_version": 1,
        "snapshot_version": 1,
        "targets_version": 1,
        "expires_at": now + timedelta(days=1),
        "consecutive_failures": 0,
    }
    return StoreSyncStateTable(**(values | columns))
