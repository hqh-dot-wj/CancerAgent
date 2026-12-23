"""平台权限目录：功能权限码、资源授权级别与动作映射、内置角色种子。

两层权限：
- 功能权限：角色 → 权限码（模块.对象.动作）。权限码目录写在代码里随功能发布；
  角色是数据库里的配置，管理员给角色勾选权限码，角色本身不写死在代码里。
- 资源权限：对单个知识库 / 智能体 / 工具 / 模型授予 查看 < 使用 < 编辑 < 管理 四级之一；
  所有者（OWNER）不落授权表，由资源自身的 owner_id 决定。

超级管理员是唯一的系统角色：不可编辑、不可删除，隐含全部权限码与全部资源动作。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import NamedTuple


class Level(IntEnum):
    """资源授权级别，数值越大权限越高。"""

    VIEW = 1
    USE = 2
    EDIT = 3
    MANAGE = 4
    OWNER = 5


class ResourceType(StrEnum):
    KNOWLEDGE_BASE = "knowledge_base"
    AGENT = "agent"
    TOOL = "tool"
    MODEL = "model"


class SubjectType(StrEnum):
    USER = "user"
    GROUP = "group"
    EVERYONE = "everyone"


EVERYONE_SUBJECT_ID = "*"


class Subject(NamedTuple):
    """授权主体：用户、部门或全员（全员的 id 固定为 '*'）。"""

    type: SubjectType
    id: str


EVERYONE = Subject(SubjectType.EVERYONE, EVERYONE_SUBJECT_ID)


@dataclass(frozen=True, slots=True)
class PermissionDef:
    code: str
    label: str
    group: str


_IAM = "用户与权限"
_AUDIT = "审计"
_KB = "知识库"
_AGENT = "智能体"
_TOOL = "工具"
_MODEL = "模型"

PERMISSIONS: tuple[PermissionDef, ...] = (
    PermissionDef("iam.directory.read", "选择用户和部门", _IAM),
    PermissionDef("iam.user.read", "查看用户", _IAM),
    PermissionDef("iam.user.create", "新建用户", _IAM),
    PermissionDef("iam.user.update", "编辑用户", _IAM),
    PermissionDef("iam.user.disable", "停用、启用和解锁用户", _IAM),
    PermissionDef("iam.user.reset_password", "重置密码", _IAM),
    PermissionDef("iam.user.delete", "删除用户", _IAM),
    PermissionDef("iam.group.read", "查看部门", _IAM),
    PermissionDef("iam.group.manage", "管理部门和成员", _IAM),
    PermissionDef("iam.role.read", "查看角色", _IAM),
    PermissionDef("iam.role.manage", "新建、编辑和删除角色", _IAM),
    PermissionDef("iam.role.assign", "分配角色", _IAM),
    PermissionDef("iam.session.read", "查看登录会话", _IAM),
    PermissionDef("iam.session.revoke", "强制下线", _IAM),
    PermissionDef("iam.grant.everyone", "授权给全员", _IAM),
    PermissionDef("audit.log.read", "查看审计日志", _AUDIT),
    PermissionDef("audit.log.export", "导出审计日志", _AUDIT),
    PermissionDef("knowledge.create", "新建知识库", _KB),
    PermissionDef("knowledge.manage_any", "管理全部知识库（不含查看内容）", _KB),
    PermissionDef("knowledge.read_any", "查看全部知识库内容", _KB),
    PermissionDef("agent.create", "新建智能体", _AGENT),
    PermissionDef("agent.manage_any", "管理全部智能体（不含查看内容）", _AGENT),
    PermissionDef("agent.read_any", "查看全部智能体内容", _AGENT),
    PermissionDef("tool.read", "查看工具", _TOOL),
    PermissionDef("tool.manage", "管理工具", _TOOL),
    PermissionDef("tool.install", "安装和升级仓库里的包", _TOOL),
    PermissionDef("model.read", "查看模型", _MODEL),
    PermissionDef("model.manage", "管理模型", _MODEL),
)

PERMISSION_CODES: frozenset[str] = frozenset(p.code for p in PERMISSIONS)

# 只含这些权限码的角色才能分配给部门；其余（用户与权限、审计、全局管理）只能分配给个人。
GROUP_BINDABLE_PERMISSIONS: frozenset[str] = frozenset(
    {"iam.directory.read", "knowledge.create", "agent.create", "tool.read", "model.read"}
)

# 资源动作 → 需要的最低级别。tool / model 没有所有者，只开放「使用」授权，
# 由 tool.manage / model.manage 负责管理（含授权）。
ACTION_LEVEL: Mapping[ResourceType, Mapping[str, Level]] = MappingProxyType(
    {
        ResourceType.KNOWLEDGE_BASE: MappingProxyType(
            {
                "view": Level.VIEW,
                "use": Level.USE,
                "edit": Level.EDIT,
                "grant": Level.MANAGE,
                "transfer": Level.OWNER,
                "delete": Level.OWNER,
            }
        ),
        ResourceType.AGENT: MappingProxyType(
            {
                "view": Level.VIEW,
                "use": Level.USE,
                "edit": Level.EDIT,
                "publish": Level.EDIT,
                "grant": Level.MANAGE,
                "api_key": Level.MANAGE,
                "logs": Level.MANAGE,
                "transfer": Level.OWNER,
                "delete": Level.OWNER,
            }
        ),
        ResourceType.TOOL: MappingProxyType({"use": Level.USE, "grant": Level.MANAGE}),
        ResourceType.MODEL: MappingProxyType({"use": Level.USE, "grant": Level.MANAGE}),
    }
)

# 每种资源可授予的级别（所有者只能转移，不能授予）。
GRANTABLE_LEVELS: Mapping[ResourceType, tuple[Level, ...]] = MappingProxyType(
    {
        ResourceType.KNOWLEDGE_BASE: (Level.VIEW, Level.USE, Level.EDIT, Level.MANAGE),
        ResourceType.AGENT: (Level.VIEW, Level.USE, Level.EDIT, Level.MANAGE),
        ResourceType.TOOL: (Level.USE,),
        ResourceType.MODEL: (Level.USE,),
    }
)

OWNERLESS_RESOURCE_TYPES: frozenset[ResourceType] = frozenset(
    {ResourceType.TOOL, ResourceType.MODEL}
)

# 无所有者资源：持有该权限码即拥有这类资源的全部动作（含授权）。
TYPE_MANAGE_PERMISSION: Mapping[ResourceType, str] = MappingProxyType(
    {ResourceType.TOOL: "tool.manage", ResourceType.MODEL: "model.manage"}
)

# 「能管不能看」：manage_any 只给 授权 / 转移 / 删除，并让资源出现在管理列表里；
# 要看内容需要 read_any，或者先给自己授权（会留审计）。
MANAGE_ANY_PERMISSION: Mapping[ResourceType, str] = MappingProxyType(
    {
        ResourceType.KNOWLEDGE_BASE: "knowledge.manage_any",
        ResourceType.AGENT: "agent.manage_any",
    }
)
READ_ANY_PERMISSION: Mapping[ResourceType, str] = MappingProxyType(
    {
        ResourceType.KNOWLEDGE_BASE: "knowledge.read_any",
        ResourceType.AGENT: "agent.read_any",
    }
)
MANAGE_ANY_ACTIONS: frozenset[str] = frozenset({"grant", "transfer", "delete"})
READ_ANY_ACTIONS: frozenset[str] = frozenset({"view"})


SUPER_ADMIN_ROLE_ID = "role_super_admin"


@dataclass(frozen=True, slots=True)
class RoleSeed:
    id: str
    name: str
    description: str
    permissions: frozenset[str]
    is_system: bool = False


_ADMIN_PERMISSIONS = PERMISSION_CODES - {"knowledge.read_any", "agent.read_any"}

# 迁移脚本按这份清单插入初始角色；除超级管理员外都可以在后台修改或删除。
DEFAULT_ROLES: tuple[RoleSeed, ...] = (
    RoleSeed(
        id=SUPER_ADMIN_ROLE_ID,
        name="超级管理员",
        description="拥有全部权限",
        permissions=frozenset(),
        is_system=True,
    ),
    RoleSeed(
        id="role_admin",
        name="管理员",
        description="管理用户、角色、审计和全部资源，不含查看他人资源内容",
        permissions=_ADMIN_PERMISSIONS,
    ),
    RoleSeed(
        id="role_builder",
        name="搭建者",
        description="新建知识库和智能体",
        permissions=frozenset(
            {"iam.directory.read", "knowledge.create", "agent.create", "tool.read", "model.read"}
        ),
    ),
    RoleSeed(
        id="role_auditor",
        name="审计员",
        description="查看和导出审计日志",
        permissions=frozenset({"audit.log.read", "audit.log.export", "iam.user.read"}),
    ),
)


def resource_actions(resource_type: ResourceType) -> frozenset[str]:
    """某类资源的全部动作名。"""
    return frozenset(ACTION_LEVEL[resource_type])


def non_group_bindable(codes: Iterable[str]) -> list[str]:
    """codes 里只能授予个人的权限码，排序；目录里已删掉的码不起作用，不算在内。"""
    return sorted(PERMISSION_CODES.intersection(codes) - GROUP_BINDABLE_PERMISSIONS)


def is_role_group_bindable(role_id: str, codes: Iterable[str]) -> bool:
    """角色能否分配给部门：超级管理员角色只能给个人，其余角色只含可授予部门的权限码时才行。"""
    return role_id != SUPER_ADMIN_ROLE_ID and not non_group_bindable(codes)
