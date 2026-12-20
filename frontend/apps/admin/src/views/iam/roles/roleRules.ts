import type { SessionMe } from '@agent-platform/auth';
import type { SearchableSubjectType, SubjectOut } from '@/api/directory';
import {
  type BindingIn,
  type PermissionOut,
  type RoleCreateIn,
  type RoleOut,
  type RoleUpdateIn,
  SUPER_ADMIN_ROLE_ID,
} from '@/api/roles';
import type { SubjectRef } from '@/components/iam/subject';

/**
 * 角色页的权限判断与数据整理（与后端 app/iam/role_service.py 的规则同一口径）。
 * 后端仍会复核；这里只决定按钮出不出现、复选框能不能勾。
 */

/** 当前登录人里与角色规则有关的部分 */
export interface Actor {
  userId: string;
  isSuperAdmin: boolean;
  /** 有效权限码（超级管理员为全部） */
  permissions: ReadonlySet<string>;
}

export interface SessionLike {
  readonly me: SessionMe | null;
  readonly isSuperAdmin: boolean;
  readonly permissions: ReadonlySet<string>;
}

const ROLE_MANAGE = 'iam.role.manage';
const ROLE_ASSIGN = 'iam.role.assign';
const DIRECTORY_READ = 'iam.directory.read';

const USER_AND_GROUP: readonly SearchableSubjectType[] = ['user', 'group'];
const USER_ONLY: readonly SearchableSubjectType[] = ['user'];

export function actorOf(session: SessionLike): Actor {
  return {
    userId: session.me?.user.id ?? '',
    isSuperAdmin: session.isSuperAdmin,
    permissions: session.permissions,
  };
}

function holds(actor: Actor, code: string): boolean {
  return actor.isSuperAdmin || actor.permissions.has(code);
}

/** 防提权：非超级管理员只能操作权限码全是自己有的角色 */
export function withinOwnPermissions(role: Pick<RoleOut, 'permissions'>, actor: Actor): boolean {
  return actor.isSuperAdmin || role.permissions.every((code) => actor.permissions.has(code));
}

/** 能否编辑、删除角色：要 iam.role.manage；系统角色不行；还要过防提权 */
export function canManageRole(role: RoleOut, actor: Actor): boolean {
  return holds(actor, ROLE_MANAGE) && !role.is_system && withinOwnPermissions(role, actor);
}

/**
 * 能否给角色添加、移除成员：要 iam.role.assign；超级管理员角色只有超级管理员能分配和撤销
 * （它的 permissions 是空数组，不能走子集判断）；其余角色过防提权。
 */
export function canAssignRole(role: RoleOut, actor: Actor): boolean {
  if (!holds(actor, ROLE_ASSIGN)) {
    return false;
  }
  if (role.is_system || role.id === SUPER_ADMIN_ROLE_ID) {
    return actor.isSuperAdmin;
  }
  return withinOwnPermissions(role, actor);
}

/** 添加成员还要能选人 */
export function canAddRoleMembers(role: RoleOut, actor: Actor): boolean {
  return canAssignRole(role, actor) && holds(actor, DIRECTORY_READ);
}

/** 复选框为什么不能勾：notOwned 自己没有这个码；personalOnly 角色已分配给部门而这个码只能授予个人 */
export type PermissionBlock = 'notOwned' | 'personalOnly';

/**
 * 编辑权限时某个码能不能勾。角色原有的码总能取消勾选（不拦着收窄权限）；
 * 新加的码：非超级管理员只能加自己有的；角色已分配给部门时只能加可授予部门的。
 */
export function permissionBlock(
  permission: PermissionOut,
  role: RoleOut,
  actor: Actor,
): PermissionBlock | undefined {
  if (role.permissions.includes(permission.code)) {
    return undefined;
  }
  if (!holds(actor, permission.code)) {
    return 'notOwned';
  }
  if (role.group_count > 0 && !permission.group_bindable) {
    return 'personalOnly';
  }
  return undefined;
}

export interface PermissionSection {
  group: string;
  items: PermissionOut[];
}

/** 权限目录按 group 分组：分组按第一次出现的顺序，组内保持目录顺序 */
export function groupPermissions(catalog: readonly PermissionOut[]): PermissionSection[] {
  const sections = new Map<string, PermissionOut[]>();
  for (const permission of catalog) {
    sections.set(permission.group, [...(sections.get(permission.group) ?? []), permission]);
  }
  return [...sections].map(([group, items]) => ({ group, items }));
}

/** 草稿里的码与角色现有的码是否一致（与顺序无关） */
export function samePermissions(draft: ReadonlySet<string>, saved: readonly string[]): boolean {
  return draft.size === new Set(saved).size && saved.every((code) => draft.has(code));
}

/** 保存时按目录顺序提交，目录外的码（目录删掉的）不再带上 */
export function orderedPermissions(
  draft: ReadonlySet<string>,
  catalog: readonly PermissionOut[],
): string[] {
  return catalog.map((permission) => permission.code).filter((code) => draft.has(code));
}

/** 添加成员时可选的主体：能分配给部门的角色可选用户和部门，否则只能选用户 */
export function bindableSubjectTypes(
  role: Pick<RoleOut, 'group_bindable'>,
): SearchableSubjectType[] {
  return [...(role.group_bindable ? USER_AND_GROUP : USER_ONLY)];
}

/** 添加成员时不能再选的主体：已经绑定的和自己（不能给自己分配角色） */
export function bindingExclusions(bound: readonly SubjectRef[], actor: Actor): SubjectRef[] {
  const self: SubjectRef = { subject_type: 'user', subject_id: actor.userId };
  return [...bound.map(({ subject_type, subject_id }) => ({ subject_type, subject_id })), self];
}

/** 自己那一行不提供移除（不能撤销自己的角色） */
export function isSelfSubject(subject: SubjectRef, actor: Actor): boolean {
  return subject.subject_type === 'user' && subject.subject_id === actor.userId;
}

/** 选人结果转成绑定请求体；全员不能绑定角色 */
export function bindingInput(subject: SubjectOut | undefined): BindingIn | undefined {
  if (!subject || subject.subject_type === 'everyone') {
    return undefined;
  }
  return { subject_type: subject.subject_type, subject_id: subject.subject_id };
}

/** 移除成员确认框的说明：撤销超级管理员、移除部门、移除用户各有不同后果 */
export function removalMessageKey(role: Pick<RoleOut, 'id'>, subject: SubjectRef): string {
  if (role.id === SUPER_ADMIN_ROLE_ID) {
    return 'roles.members.revokeSuperAdmin';
  }
  return subject.subject_type === 'group'
    ? 'roles.members.removeGroup'
    : 'roles.members.removeUser';
}

export interface UsagePart {
  key: 'roles.usage.users' | 'roles.usage.groups';
  count: number;
}

/** 分配情况，如「3 人 · 1 个部门」；为 0 的部分不显示 */
export function roleUsage(role: Pick<RoleOut, 'user_count' | 'group_count'>): UsagePart[] {
  const parts: UsagePart[] = [
    { key: 'roles.usage.users', count: role.user_count },
    { key: 'roles.usage.groups', count: role.group_count },
  ];
  return parts.filter((part) => part.count > 0);
}

/** 列表变化后要选中的角色：原来选中的还在就保留，否则选第一个；没有角色时为空串 */
export function pickSelectedRole(roles: readonly RoleOut[], currentId: string): string {
  if (roles.some((role) => role.id === currentId)) {
    return currentId;
  }
  return roles[0]?.id ?? '';
}

/** 角色表单：只有名称和描述，权限在详情的「权限」页签里勾选 */
export interface RoleForm {
  name: string;
  description: string;
}

export function roleFormOf(role?: RoleOut): RoleForm {
  return { name: role?.name ?? '', description: role?.description ?? '' };
}

export function roleCreateInput(form: RoleForm): RoleCreateIn {
  return { name: form.name.trim(), description: form.description.trim(), permissions: [] };
}

/** 编辑：只带改了的字段（名称、描述都去首尾空白，与后端一致） */
export function roleUpdatePatch(role: RoleOut, form: RoleForm): RoleUpdateIn {
  const patch: RoleUpdateIn = {};
  const name = form.name.trim();
  const description = form.description.trim();
  if (name !== role.name) {
    patch.name = name;
  }
  if (description !== role.description) {
    patch.description = description;
  }
  return patch;
}
