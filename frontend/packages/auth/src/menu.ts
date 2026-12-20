/** 菜单过滤只关心的路由字段（vue-router 的 RouteRecordRaw 满足它） */
export interface MenuRouteLike<T> {
  path: string;
  meta?: Readonly<Record<string, unknown>>;
  children?: readonly T[];
}

function isVisible<T extends MenuRouteLike<T>>(route: T, has: (code: string) => boolean): boolean {
  const meta = route.meta ?? {};
  if (meta.hidden === true) {
    return false;
  }
  return typeof meta.perm !== 'string' || has(meta.perm);
}

/**
 * 按 meta.perm 过滤菜单树：去掉 hidden 的项、没有权限的项，以及过滤后没有可见子项的分组。
 * 不修改入参，有子项的节点返回浅拷贝。
 */
export function filterMenuRoutes<T extends MenuRouteLike<T>>(
  routes: readonly T[],
  has: (code: string) => boolean,
): T[] {
  const result: T[] = [];
  for (const route of routes) {
    if (!isVisible(route, has)) {
      continue;
    }
    if (route.children === undefined) {
      result.push(route);
      continue;
    }
    const children = filterMenuRoutes(route.children, has);
    if (children.length > 0) {
      result.push({ ...route, children });
    }
  }
  return result;
}

/** 拼接父子路由路径：子路径以 / 开头时按绝对路径处理 */
export function joinRoutePath(parent: string, path: string): string {
  if (path.startsWith('/')) {
    return path;
  }
  const base = parent.endsWith('/') ? parent.slice(0, -1) : parent;
  return path ? `${base}/${path}` : base || '/';
}

/** 菜单树里第一个叶子的完整路径（首页跳转用）；树为空时返回 undefined */
export function firstMenuPath<T extends MenuRouteLike<T>>(
  routes: readonly T[],
  parentPath = '',
): string | undefined {
  for (const route of routes) {
    const path = joinRoutePath(parentPath, route.path);
    if (route.children === undefined || route.children.length === 0) {
      return path;
    }
    const child = firstMenuPath(route.children, path);
    if (child !== undefined) {
      return child;
    }
  }
  return undefined;
}
