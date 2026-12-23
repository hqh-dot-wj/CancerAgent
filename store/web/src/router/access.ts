import type { Me } from '@/api/types';

/**
 * 页面要什么身份（docs/design/store-v1.md 4.2 的权限表）。这里只决定显示什么、能不能进页面，
 * 真正的权限由后端的守卫判断。
 */
export type Access = 'publisher' | 'upload' | 'owner' | 'staff' | 'admin';

const RULES: Readonly<Record<Access, (me: Me) => boolean>> = {
  publisher: (me) => me.publisher !== null,
  // 发布者停用以后不能再上传
  upload: (me) => me.publisher?.status === 'active',
  owner: (me) => me.publisher?.role === 'owner',
  staff: (me) => me.kind === 'staff',
  admin: (me) => me.staff_role === 'admin',
};

/** 满足其中一种就行；没写要求的登录即可 */
export function canAccess(me: Me, access: readonly Access[] | undefined): boolean {
  return access === undefined || access.some((rule) => RULES[rule](me));
}
