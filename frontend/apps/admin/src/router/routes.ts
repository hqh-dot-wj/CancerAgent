import { filterMenuRoutes, firstMenuPath } from '@agent-platform/auth';
import type { RouteRecordRaw } from 'vue-router';
import { useSessionStore } from '@/stores/session';

export const ROUTE_NAMES = {
  login: 'Login',
  password: 'Password',
  forbidden: 'Forbidden',
  notFound: 'NotFound',
  home: 'Home',
  users: 'IamUsers',
  groups: 'IamGroups',
  roles: 'IamRoles',
  audit: 'Audit',
  knowledgeList: 'KnowledgeList',
  knowledgeDetail: 'KnowledgeDetail',
  agentList: 'AgentList',
  agentDetail: 'AgentDetail',
  modelProviders: 'ModelProviders',
  modelList: 'ModelList',
  embeddingSpaces: 'EmbeddingSpaces',
  modelRoutes: 'ModelRoutes',
  modelUsage: 'ModelUsage',
  toolList: 'ToolList',
  toolDetail: 'ToolDetail',
  toolStore: 'ToolStore',
  toolStorePackage: 'ToolStorePackage',
  egressRules: 'EgressRules',
} as const;

/** 知识库列表的完整路径：详情页用它高亮菜单，也用来返回列表 */
export const KNOWLEDGE_LIST_PATH = '/knowledge';
/** 智能体列表的完整路径：详情页用它高亮菜单 */
export const AGENT_LIST_PATH = '/agents';
/** 工具列表的完整路径：工具详情用它高亮菜单，也用来返回列表 */
export const TOOL_LIST_PATH = '/tools/list';
export const TOOL_STORE_PATH = '/tools/store';

/**
 * 左侧菜单 = AdminLayout 的子路由。新增页面时配 meta.perm（进入需要的权限码）与 meta.i18nKey（菜单名），
 * routes.test.ts 会检查每个页面都声明了权限。
 */
export const menuRoutes: RouteRecordRaw[] = [
  {
    // 只要求登录：能看到哪些知识库由后端按授权过滤，没有授权的人看到空列表
    path: 'knowledge',
    name: ROUTE_NAMES.knowledgeList,
    component: () => import('@/views/knowledge/KnowledgeListView.vue'),
    meta: { i18nKey: 'menus.knowledge', icon: 'knowledge' },
  },
  {
    // 只要求登录：能看到哪些智能体由后端按授权过滤，没有授权的人看到空列表
    path: 'agents',
    name: ROUTE_NAMES.agentList,
    component: () => import('@/views/agents/AgentListView.vue'),
    meta: { i18nKey: 'menus.agents', icon: 'agents' },
  },
  {
    path: 'models',
    redirect: '/',
    meta: { i18nKey: 'menus.models', icon: 'models' },
    children: [
      {
        // 供应商列表带凭据前缀，后端要求 model.manage
        path: 'providers',
        name: ROUTE_NAMES.modelProviders,
        component: () => import('@/views/models/ProvidersView.vue'),
        meta: { perm: 'model.manage', i18nKey: 'menus.providers' },
      },
      {
        path: 'list',
        name: ROUTE_NAMES.modelList,
        component: () => import('@/views/models/ModelsView.vue'),
        meta: { perm: 'model.read', i18nKey: 'menus.modelList' },
      },
      {
        path: 'spaces',
        name: ROUTE_NAMES.embeddingSpaces,
        component: () => import('@/views/models/SpacesView.vue'),
        meta: { perm: 'model.read', i18nKey: 'menus.embeddingSpaces' },
      },
      {
        path: 'routes',
        name: ROUTE_NAMES.modelRoutes,
        component: () => import('@/views/models/RoutesView.vue'),
        meta: { perm: 'model.read', i18nKey: 'menus.modelRoutes' },
      },
      {
        // 按知识库、用户、凭据看和明细要 model.manage，页面里按权限显示（model-hub-v2.md 第 7.1 节）
        path: 'usage',
        name: ROUTE_NAMES.modelUsage,
        component: () => import('@/views/models/usage/UsageView.vue'),
        meta: { perm: 'model.read', i18nKey: 'menus.modelUsage' },
      },
    ],
  },
  {
    path: 'tools',
    redirect: '/',
    meta: { i18nKey: 'menus.tools', icon: 'tools' },
    children: [
      {
        path: 'list',
        name: ROUTE_NAMES.toolList,
        component: () => import('@/views/tools/ToolListView.vue'),
        meta: { perm: 'tool.read', i18nKey: 'menus.toolList' },
      },
      {
        // 没有启用仓库时菜单里不显示（menu.ts）；直接打开地址由页面给空态。安装要 tool.install
        path: 'store',
        name: ROUTE_NAMES.toolStore,
        component: () => import('@/views/tools/store/StoreListView.vue'),
        meta: { perm: 'tool.read', i18nKey: 'menus.toolStore' },
      },
      {
        // 修改要 tool.manage，页内按权限显示按钮
        path: 'egress',
        name: ROUTE_NAMES.egressRules,
        component: () => import('@/views/tools/EgressRulesView.vue'),
        meta: { perm: 'tool.read', i18nKey: 'menus.egressRules' },
      },
    ],
  },
  {
    path: 'iam',
    // 直接访问分组路径时交给首页挑第一个有权限的页面
    redirect: '/',
    meta: { i18nKey: 'menus.iam', icon: 'iam' },
    children: [
      {
        path: 'users',
        name: ROUTE_NAMES.users,
        component: () => import('@/views/iam/UsersView.vue'),
        meta: { perm: 'iam.user.read', i18nKey: 'menus.users' },
      },
      {
        path: 'groups',
        name: ROUTE_NAMES.groups,
        component: () => import('@/views/iam/GroupsView.vue'),
        meta: { perm: 'iam.group.read', i18nKey: 'menus.groups' },
      },
      {
        path: 'roles',
        name: ROUTE_NAMES.roles,
        component: () => import('@/views/iam/RolesView.vue'),
        meta: { perm: 'iam.role.read', i18nKey: 'menus.roles' },
      },
    ],
  },
  {
    path: 'audit',
    name: ROUTE_NAMES.audit,
    component: () => import('@/views/audit/AuditView.vue'),
    meta: { perm: 'audit.log.read', i18nKey: 'menus.audit', icon: 'audit' },
  },
];

/** 首页：跳到第一个有权限的菜单页；一个都没有时留在首页显示「暂无可用功能」 */
export function redirectToFirstMenu(): string | true {
  const session = useSessionStore();
  const visible = filterMenuRoutes(menuRoutes, (code) => session.has(code));
  return firstMenuPath(visible, '/') ?? true;
}

export const routes: RouteRecordRaw[] = [
  {
    path: '/login',
    name: ROUTE_NAMES.login,
    component: () => import('@/views/auth/LoginView.vue'),
    meta: { public: true, i18nKey: 'auth.login' },
  },
  {
    path: '/password',
    name: ROUTE_NAMES.password,
    component: () => import('@/views/auth/PasswordView.vue'),
    meta: { i18nKey: 'auth.changePassword' },
  },
  {
    path: '/403',
    name: ROUTE_NAMES.forbidden,
    component: () => import('@/views/error/ForbiddenView.vue'),
    meta: { public: true, i18nKey: 'errorPage.forbidden' },
  },
  {
    path: '/',
    component: () => import('@/layouts/AdminLayout.vue'),
    children: [
      {
        path: '',
        name: ROUTE_NAMES.home,
        component: () => import('@/views/HomeView.vue'),
        beforeEnter: redirectToFirstMenu,
        meta: { hidden: true },
      },
      ...menuRoutes,
      {
        // 详情页不进菜单；没有权限时接口返回 404，页内显示「不存在或无权访问」
        path: 'knowledge/:kbId',
        name: ROUTE_NAMES.knowledgeDetail,
        component: () => import('@/views/knowledge/KnowledgeDetailView.vue'),
        meta: { hidden: true, activeMenu: KNOWLEDGE_LIST_PATH, i18nKey: 'menus.knowledge' },
      },
      {
        // 工具详情不进菜单，高亮工具列表（toolhub-v1.md 12.1）
        path: 'tools/:toolId',
        name: ROUTE_NAMES.toolDetail,
        component: () => import('@/views/tools/ToolDetailView.vue'),
        meta: {
          perm: 'tool.read',
          hidden: true,
          activeMenu: TOOL_LIST_PATH,
          i18nKey: 'menus.toolList',
        },
      },
      {
        // 包 ID 是「命名空间/名字」，在路径里占两段（store-v1.md 12.1）
        path: 'tools/store/:namespace/:name',
        name: ROUTE_NAMES.toolStorePackage,
        component: () => import('@/views/tools/store/StorePackageView.vue'),
        meta: {
          perm: 'tool.read',
          hidden: true,
          activeMenu: TOOL_STORE_PATH,
          i18nKey: 'menus.toolStore',
        },
      },
      {
        // 同上，无权时接口 404；编排页签要占满内容区，主区的内边距和滚动交给页面自己管
        path: 'agents/:agentId',
        name: ROUTE_NAMES.agentDetail,
        component: () => import('@/views/agents/AgentDetailView.vue'),
        meta: {
          hidden: true,
          activeMenu: AGENT_LIST_PATH,
          i18nKey: 'menus.agents',
          fullHeight: true,
        },
      },
    ],
  },
  {
    path: '/:pathMatch(.*)*',
    name: ROUTE_NAMES.notFound,
    component: () => import('@/views/error/NotFoundView.vue'),
    meta: { public: true, i18nKey: 'errorPage.notFound' },
  },
];
