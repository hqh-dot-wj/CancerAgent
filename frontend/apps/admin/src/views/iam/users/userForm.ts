import type { UserCreateIn, UserListQuery, UserOut, UserStatus, UserUpdateIn } from '@/api/users';

/** 与后端 app/iam/schemas/users.py、bootstrap.USERNAME_RE 一致 */
export const USERNAME_MIN_LENGTH = 3;
export const USERNAME_MAX_LENGTH = 64;
export const DISPLAY_NAME_MAX_LENGTH = 128;
export const EMAIL_MAX_LENGTH = 255;
/** 列表关键词上限（app/iam/api/users.py 的 QUERY_MAX_LENGTH） */
export const SEARCH_MAX_LENGTH = 128;

const USERNAME_DISALLOWED = /[^a-z0-9._-]/g;
const USERNAME_LEADING_SEPARATORS = /^[._-]+/;
/** 只挡明显填错的值，与后端 _EMAIL_PATTERN 相同 */
const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

/**
 * 用户名输入掩码：转小写，只留小写字母、数字和 . _ -，开头只能是字母或数字。
 * 后端同样去空白、转小写，输入框里看到的就是最终的用户名，剩下只可能「太短」。
 */
export function maskUsername(value: string): string {
  return value
    .toLowerCase()
    .replace(USERNAME_DISALLOWED, '')
    .replace(USERNAME_LEADING_SEPARATORS, '')
    .slice(0, USERNAME_MAX_LENGTH);
}

export function usernameTooShort(username: string): boolean {
  return username.length < USERNAME_MIN_LENGTH;
}

/** 邮箱选填：空白视为未填，填了就要像个邮箱 */
export function emailInvalid(email: string): boolean {
  const value = email.trim();
  return value !== '' && !EMAIL_PATTERN.test(value);
}

export interface ProfileForm {
  displayName: string;
  email: string;
}

export interface CreateForm extends ProfileForm {
  username: string;
  groupIds: string[];
}

export function emptyCreateForm(): CreateForm {
  return { username: '', displayName: '', email: '', groupIds: [] };
}

export function createPayload(form: CreateForm): UserCreateIn {
  return {
    username: form.username,
    display_name: form.displayName.trim(),
    email: form.email.trim() || null,
    group_ids: [...form.groupIds],
  };
}

export function profileForm(user: Pick<UserOut, 'display_name' | 'email'>): ProfileForm {
  return { displayName: user.display_name, email: user.email ?? '' };
}

/** 只带改了的字段（邮箱清空传 null）；什么都没改时是空对象，调用方不发请求 */
export function profilePatch(
  user: Pick<UserOut, 'display_name' | 'email'>,
  form: ProfileForm,
): UserUpdateIn {
  const patch: UserUpdateIn = {};
  const displayName = form.displayName.trim();
  const email = form.email.trim() || null;
  if (displayName !== user.display_name) {
    patch.display_name = displayName;
  }
  if (email !== user.email) {
    patch.email = email;
  }
  return patch;
}

/** 两组 id 是否相同（不计顺序）：部门、角色没改时不发请求 */
export function sameIds(left: readonly string[], right: readonly string[]): boolean {
  const wanted = new Set(right);
  return new Set(left).size === wanted.size && left.every((id) => wanted.has(id));
}

export const USER_STATUSES: readonly UserStatus[] = ['active', 'disabled'];

export interface UserFilterState {
  q: string;
  status: UserStatus | undefined;
  /** GroupTreeSelect 单选的值：最多一个部门 id */
  groupIds: string[];
  roleId: string | undefined;
}

export function emptyFilters(): UserFilterState {
  return { q: '', status: undefined, groupIds: [], roleId: undefined };
}

/** 筛选条件 → 列表查询参数；按部门筛选沿用后端默认的「含下级部门」 */
export function userListQuery(filters: UserFilterState): UserListQuery {
  return {
    q: filters.q.trim() || undefined,
    status: filters.status || undefined,
    group_id: filters.groupIds[0],
    role_id: filters.roleId || undefined,
  };
}
