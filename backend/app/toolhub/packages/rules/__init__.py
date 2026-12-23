"""包规则：解包、清单、SKILL.md、风险等级、权限摘要（docs/design/store-v1.md 3.5–3.7）。

这个目录和平台的 backend/app/toolhub/packages/rules/ 逐字节相同（平台侧有测试比对），所以：

- 只用标准库、jsonschema、packaging、PyYAML 和相对导入，不 import 应用里别的模块；
- 改规则时两边一起改，并在 docs/api/agentpkg/vectors/ 补向量。

契约（错误码、位置的写法、权限变化的格式）见 docs/api/agentpkg/README.md。
"""

from .changes import PermissionChange, is_expanded, permission_changes
from .inspection import (
    InspectedPackage,
    inspect_package,
    list_package_files,
    read_identity,
    read_package_file,
    read_package_files,
)
from .issues import ISSUES_MAX, Issue, IssueCode, PackageRejected
from .manifest import PackageFacts, inspect_manifest
from .model import PackageFile, PackageIdentity, SkillDocument
from .permissions import permissions_digest
from .skill_md import inspect_skill_md

__all__ = [
    "ISSUES_MAX",
    "InspectedPackage",
    "Issue",
    "IssueCode",
    "PackageFacts",
    "PackageFile",
    "PackageIdentity",
    "PackageRejected",
    "PermissionChange",
    "SkillDocument",
    "inspect_manifest",
    "inspect_package",
    "inspect_skill_md",
    "is_expanded",
    "list_package_files",
    "permission_changes",
    "permissions_digest",
    "read_identity",
    "read_package_file",
    "read_package_files",
]
