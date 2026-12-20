/**
 * 权限判断的纯函数与资源授权级别（与后端 app/iam/permissions.py 保持一致）。
 */

/** 资源授权级别，数值越大权限越高；所有者不能授予，只能转移。界面上的名称在应用的 grant.levels 文案里。 */
export enum ResourceLevel {
  View = 1,
  Use = 2,
  Edit = 3,
  Manage = 4,
  Owner = 5,
}

/**
 * 资源动作判断：后端按当前登录人算好 my_actions，前端只看里面有没有。
 * 没有返回 my_actions（未加载、无权限）时一律为否。
 */
export function can(actions: readonly string[] | null | undefined, action: string): boolean {
  return actions?.includes(action) ?? false;
}

/** 功能权限码是否在有效权限里；超级管理员的判断由会话层负责。 */
export function hasPermission(
  permissions: Iterable<string> | null | undefined,
  code: string,
): boolean {
  if (!permissions) {
    return false;
  }
  if (permissions instanceof Set) {
    return permissions.has(code);
  }
  for (const item of permissions) {
    if (item === code) {
      return true;
    }
  }
  return false;
}
