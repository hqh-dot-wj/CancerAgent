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
  /** 不进菜单的页面（如详情页）高亮哪个菜单项：填那个菜单页的完整路径 */
  activeMenu?: string;
  /** 页面占满内容区、自己管高度和滚动（如智能体编排）：布局去掉主区的内边距和滚动 */
  fullHeight?: boolean;
  keepAlive?: boolean;
  rank?: number;
}
