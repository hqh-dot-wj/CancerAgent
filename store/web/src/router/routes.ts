import type { RouteLocationRaw, RouteRecordRaw } from 'vue-router';
import type { Me, PackageRef, VersionRef } from '@/api/types';
import { canAccess } from './access';

export const ROUTE_NAMES = {
  login: 'Login',
  accountLink: 'AccountLink',
  invitation: 'Invitation',
  forbidden: 'Forbidden',
  notFound: 'NotFound',
  home: 'Home',
  account: 'Account',
  packages: 'Packages',
  package: 'Package',
  version: 'Version',
  upload: 'Upload',
  namespaces: 'Namespaces',
  members: 'Members',
  reviews: 'Reviews',
  review: 'Review',
  publishers: 'Publishers',
  publisher: 'Publisher',
  accounts: 'Accounts',
  signing: 'Signing',
} as const;

/**
 * 侧边菜单，按这个顺序显示；/ 跳到其中第一个能用的（docs/design/store-v1.md 第 13 节）。
 * meta.access 按 /me 的身份判断。
 */
export const menuRoutes: RouteRecordRaw[] = [
  {
    path: 'reviews',
    name: ROUTE_NAMES.reviews,
    component: () => import('@/views/review/ReviewQueueView.vue'),
    meta: { titleKey: 'menus.reviews', access: ['staff'] },
  },
  {
    path: 'packages',
    name: ROUTE_NAMES.packages,
    component: () => import('@/views/packages/PackageListView.vue'),
    meta: { titleKey: 'menus.packages', access: ['publisher', 'staff'] },
  },
  {
    path: 'upload',
    name: ROUTE_NAMES.upload,
    component: () => import('@/views/publisher/UploadView.vue'),
    meta: { titleKey: 'menus.upload', access: ['upload'] },
  },
  {
    path: 'namespaces',
    name: ROUTE_NAMES.namespaces,
    component: () => import('@/views/publisher/NamespacesView.vue'),
    meta: { titleKey: 'menus.namespaces', access: ['owner'] },
  },
  {
    path: 'members',
    name: ROUTE_NAMES.members,
    component: () => import('@/views/publisher/MembersView.vue'),
    meta: { titleKey: 'menus.members', access: ['owner'] },
  },
  {
    path: 'publishers',
    name: ROUTE_NAMES.publishers,
    component: () => import('@/views/admin/PublisherListView.vue'),
    meta: { titleKey: 'menus.publishers', access: ['admin'] },
  },
  {
    path: 'accounts',
    name: ROUTE_NAMES.accounts,
    component: () => import('@/views/admin/AccountListView.vue'),
    meta: { titleKey: 'menus.accounts', access: ['admin'] },
  },
  {
    path: 'signing',
    name: ROUTE_NAMES.signing,
    component: () => import('@/views/admin/SigningView.vue'),
    meta: { titleKey: 'menus.signing', access: ['admin'] },
  },
];

/** 不进菜单的页面 */
const detailRoutes: RouteRecordRaw[] = [
  {
    path: 'packages/:namespace/:name',
    name: ROUTE_NAMES.package,
    component: () => import('@/views/packages/PackageDetailView.vue'),
    meta: {
      titleKey: 'menus.packages',
      access: ['publisher', 'staff'],
      menu: ROUTE_NAMES.packages,
    },
  },
  {
    path: 'packages/:namespace/:name/versions/:version',
    name: ROUTE_NAMES.version,
    component: () => import('@/views/packages/VersionDetailView.vue'),
    meta: {
      titleKey: 'menus.packages',
      access: ['publisher', 'staff'],
      menu: ROUTE_NAMES.packages,
    },
  },
  {
    path: 'reviews/:namespace/:name/:version',
    name: ROUTE_NAMES.review,
    component: () => import('@/views/review/ReviewView.vue'),
    meta: { titleKey: 'menus.reviews', access: ['staff'], menu: ROUTE_NAMES.reviews },
  },
  {
    path: 'publishers/:publisher',
    name: ROUTE_NAMES.publisher,
    component: () => import('@/views/admin/PublisherDetailView.vue'),
    meta: { titleKey: 'menus.publishers', access: ['admin'], menu: ROUTE_NAMES.publishers },
  },
  {
    path: 'account',
    name: ROUTE_NAMES.account,
    component: () => import('@/views/auth/AccountView.vue'),
    meta: { titleKey: 'account.title' },
  },
];

/** 登录以后先去哪个页面；一个能用的都没有时留在首页，显示「暂无可用功能」 */
export function firstPage(me: Me | null): RouteLocationRaw | undefined {
  const route = menuRoutes.find((item) => me !== null && canAccess(me, item.meta?.access));
  return route && { name: route.name };
}

/** 包 ID 是「命名空间/名称」，页面和接口的路径都写成两段 */
export function packageRef(packageId: string): PackageRef {
  const [namespace = '', name = ''] = packageId.split('/');
  return { namespace, name };
}

export function packageLocation(packageId: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.package, params: { ...packageRef(packageId) } };
}

export function versionRef(packageId: string, version: string): VersionRef {
  return { ...packageRef(packageId), version };
}

export function versionLocation(packageId: string, version: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.version, params: { ...versionRef(packageId, version) } };
}

export function reviewLocation(packageId: string, version: string): RouteLocationRaw {
  return { name: ROUTE_NAMES.review, params: { ...versionRef(packageId, version) } };
}

export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: ROUTE_NAMES.login,
    component: () => import('@/views/auth/LoginView.vue'),
    meta: { public: true, titleKey: 'auth.login' },
  },
  {
    // 地址由后端拼：STORE_WEB_BASE_URL/links/<令牌>
    path: '/links/:token',
    name: ROUTE_NAMES.accountLink,
    component: () => import('@/views/auth/AccountLinkView.vue'),
    meta: { public: true, titleKey: 'link.setup' },
  },
  {
    // STORE_WEB_BASE_URL/invitations/<令牌>
    path: '/invitations/:token',
    name: ROUTE_NAMES.invitation,
    component: () => import('@/views/auth/InvitationView.vue'),
    meta: { public: true, titleKey: 'invitation.title' },
  },
  {
    path: '/403',
    name: ROUTE_NAMES.forbidden,
    component: () => import('@/views/error/ForbiddenView.vue'),
    meta: { public: true, titleKey: 'errorPage.forbidden' },
  },
  {
    path: '/',
    component: () => import('@/layouts/AppLayout.vue'),
    children: [
      {
        path: '',
        name: ROUTE_NAMES.home,
        component: () => import('@/views/HomeView.vue'),
      },
      ...menuRoutes,
      ...detailRoutes,
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: ROUTE_NAMES.notFound,
    component: () => import('@/views/error/NotFoundView.vue'),
    meta: { public: true, titleKey: 'errorPage.notFound' },
  },
];
