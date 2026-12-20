export const APP_NAME = '企业智能体平台';

export const API_PREFIX = {
  admin: '/api/admin/v1',
  portal: '/api/portal/v1',
  open: '/api/open/v1',
  store: '/store/api/v1',
} as const;

export { ResourceLevel, can, hasPermission } from './access';
export { EMPTY_VALUE, formatDate, formatDateTime } from './format';
export { nameIssue, type NameIssue, type NameRuleOptions } from './names';

/** 跨应用共享的 Vue Router RouteMeta 扩展接口 */
export interface AppRouteMeta {
  title?: string;
  i18nKey?: string;
  icon?: string;
  /** 进入该路由需要的功能权限码（如 iam.user.read）；不填表示登录即可 */
  perm?: string;
  /** 公开路由：不登录也能进（登录页、403、404） */
  public?: boolean;
  requiresAuth?: boolean;
  hidden?: boolean;
  keepAlive?: boolean;
  rank?: number;
}
