import { flushPromises } from '@vue/test-utils';
import { ElMessageBox } from 'element-plus';
import { describe, expect, it, vi } from 'vitest';
import { request } from '@/api/http';
import type { Me } from '@/api/types';
import { useSessionStore } from '@/stores/session';
import {
  ADMIN,
  clickButton,
  DISABLED_OWNER,
  findButton,
  makeAccount,
  makeVersion,
  MEMBER,
  openPage,
  OWNER,
  pageOf,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';
import { holdReply } from '@/testing/flows';
import { menuFor } from './menu';

const PAGES = [
  '/reviews',
  '/packages',
  '/upload',
  '/namespaces',
  '/members',
  '/publishers',
  '/accounts',
  '/signing',
];
const PACKAGES = pageOf([]);
const EXPIRED = new Problem(401, 'UNAUTHENTICATED');

/** 身份、首页去哪、能进哪些页面 */
const ROLES: [string, Me, string, string[]][] = [
  ['发布者的负责人', OWNER, '/packages', ['/packages', '/upload', '/namespaces', '/members']],
  ['发布者的成员', MEMBER, '/packages', ['/packages', '/upload']],
  ['停用的发布者', DISABLED_OWNER, '/packages', ['/packages', '/namespaces', '/members']],
  ['审核员', REVIEWER, '/reviews', ['/reviews', '/packages']],
  [
    '仓库管理员',
    ADMIN,
    '/reviews',
    ['/reviews', '/packages', '/publishers', '/accounts', '/signing'],
  ],
];

describe('没登录', () => {
  it('去登录页，记住原来的地址和查询参数', async () => {
    stubApi();
    const { router } = await openPage('/packages/com.example/tool?tab=files');
    expect(router.currentRoute.value).toMatchObject({
      path: '/login',
      query: { redirect: '/packages/com.example/tool?tab=files' },
    });
  });

  it('打开首页的，地址里不带 redirect', async () => {
    stubApi();
    const { router } = await openPage('/');
    expect(router.currentRoute.value.fullPath).toBe('/login');
    // 本来就没登录，不说登录过期
    expect(pageText()).not.toContain('过期');
  });

  it('刚打开页面先问 /me：401 去登录页，有人就照常进', async () => {
    stubApi({ 'GET /me': new Problem(401, 'UNAUTHENTICATED') });
    const signedOut = await openPage('/packages', 'unknown');
    expect(signedOut.router.currentRoute.value.path).toBe('/login');

    const api = stubApi({ 'GET /me': REVIEWER, 'GET /packages': PACKAGES });
    const signedIn = await openPage('/packages', 'unknown');
    expect(signedIn.router.currentRoute.value.path).toBe('/packages');
    expect(api.sent('GET /me')).toHaveLength(1);
  });

  it.each([
    ['设置密码的链接', '/links/test-token-01', 'GET /account-links/test-token-01'],
    ['邀请', '/invitations/test-token-01', 'GET /invitations/test-token-01'],
  ])('%s不用登录，也不去问 /me', async (_, path, route) => {
    const api = stubApi();
    const { router } = await openPage(path, 'unknown');
    expect(router.currentRoute.value.path).toBe(path);
    expect(api.calls.map((call) => `${call.method} ${call.path}`)).toEqual([route]);
  });
});

describe('按身份进页面', () => {
  it.each(ROLES)(
    '%s：首页跳到第一个能用的，菜单和能进的页面一致，其余去 403',
    async (_, me, home, allowed) => {
      stubApi({ 'GET /me': me });
      const { router } = await openPage('/', me);
      expect(router.currentRoute.value.path).toBe(home);
      expect(menuFor(me).map((item) => item.path)).toEqual(allowed);
      for (const page of PAGES) {
        await router.push(page);
        const expected = allowed.includes(page) ? page : '/403';
        expect(router.currentRoute.value.path, page).toBe(expected);
      }
    },
  );

  it('发布者打开审核页、别的发布者的管理页，看到的是没有权限', async () => {
    const api = stubApi();
    const { router } = await openPage('/reviews/com.example/tool/1.0.0', OWNER);
    expect(router.currentRoute.value.path).toBe('/403');
    expect(pageText()).toContain('没有权限访问这个页面');
    await router.push('/publishers/other-team');
    expect(router.currentRoute.value.path).toBe('/403');
    expect(api.calls).toEqual([]);
  });

  it('不存在的地址显示 404 页', async () => {
    stubApi();
    await openPage('/no/such/page', OWNER);
    expect(pageText()).toContain('页面不存在');
  });

  it('登录过的再打开登录页，回到要去的地址；地址又是登录页时回首页', async () => {
    stubApi({ 'GET /packages': PACKAGES });
    const { router } = await openPage('/login?redirect=/upload', OWNER);
    expect(router.currentRoute.value.path).toBe('/upload');
    await router.push('/login?redirect=/login');
    expect(router.currentRoute.value.path).toBe('/packages');
  });
});

describe('用着的时候身份变了', () => {
  it.each([
    ['/me 也说没登录', EXPIRED],
    ['/me 问不到', new Problem(502, 'BAD_GATEWAY')],
  ])('会话过期（%s）：去登录页，记住当前地址，写明是登录过期', async (_, me) => {
    stubApi({ 'GET /packages': EXPIRED, 'GET /me': me });
    const { router } = await openPage('/packages', OWNER);
    await waitFor(() =>
      expect(router.currentRoute.value).toMatchObject({
        path: '/login',
        query: { redirect: '/packages' },
      }),
    );
    await waitFor(() =>
      expect(document.querySelector('form .el-alert')?.textContent).toContain('登录已过期'),
    );
  });

  it('上一个会话的请求晚到 401：现在的会话还有效，留在原页', async () => {
    const api = stubApi({
      'GET /publishers/example-team/members': { members: [], invitations: [] },
      'POST /auth/logout': () => undefined,
      'POST /auth/login': OWNER,
      'GET /me': OWNER,
    });
    const { router } = await openPage('/members', OWNER);
    const finish = holdReply(api, 'GET /packages');
    const late = request('/packages').catch((error: unknown) => error);
    const session = useSessionStore();
    await session.logout();
    await session.login({ email: OWNER.email, password: 'test-password-value-01' });
    finish(EXPIRED);
    await late;
    expect(session.me?.id).toBe(OWNER.id);
    // 等它问过 /me 再看一次
    await waitFor(() => expect(api.sent('GET /me')).toHaveLength(1));
    await flushPromises();
    expect(session.me?.id).toBe(OWNER.id);
    expect(session.expired).toBe(false);
    expect(router.currentRoute.value.path).toBe('/members');
  });

  it('降成了成员：接口 403 以后重新取 /me，当前页不能看了就去 403 页', async () => {
    const api = stubApi({
      'GET /publishers/example-team/members': new Problem(403, 'PERMISSION_DENIED'),
      'GET /me': MEMBER,
    });
    const { router } = await openPage('/members', OWNER);
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/403'));
    expect(api.sent('GET /me')).toHaveLength(1);
    // 403 页说的就是没有权限，不再弹一遍
    expect(document.querySelector('.el-message')).toBeNull();
  });

  it('发布者被停用：上传页换成 403 页，原因用消息说出来', async () => {
    stubApi({
      'POST /packages/uploads': new Problem(403, 'PUBLISHER_DISABLED'),
      'GET /me': DISABLED_OWNER,
    });
    const { router } = await openPage('/upload', OWNER);
    await request('/packages/uploads', { method: 'POST' }).catch(() => undefined);
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/403'));
    await waitFor(() =>
      expect(document.querySelector('.el-message--error')?.textContent).toContain('发布者已停用'),
    );
  });

  it('403 只是这一次操作不行、身份没变：留在当前页', async () => {
    const api = stubApi({
      'GET /packages': new Problem(403, 'PERMISSION_DENIED'),
      'GET /me': OWNER,
    });
    const { router } = await openPage('/packages', OWNER);
    await waitFor(() => expect(api.sent('GET /me')).toHaveLength(1));
    await waitFor(() => expect(pageText()).toContain('没有权限'));
    expect(router.currentRoute.value.path).toBe('/packages');
  });
});

describe('确认框跟着页面走', () => {
  const box = () => document.querySelector('.el-message-box');

  async function openConfirm() {
    const api = stubApi({
      'GET /admin/accounts': pageOf([makeAccount({ id: 'acc_other' })]),
      'GET /admin/signing': { roles: [], pending_changes: 0, busy: false, last_error: null },
    });
    const page = await openPage('/signing', ADMIN);
    await page.router.push('/accounts');
    await waitFor(() => expect(findButton('停用')).toBeDefined());
    clickButton('停用');
    await waitFor(() => expect(box()).not.toBeNull());
    return { ...page, api };
  }

  it('后退到别的页面，确认框一起关掉，什么都没执行', async () => {
    const { router, api } = await openConfirm();
    router.back();
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/signing'));
    await waitFor(() => expect(box()).toBeNull());
    expect(api.sent('POST /admin/accounts/acc_other/disable')).toEqual([]);
  });

  it('会话过期到了登录页，确认框也关掉', async () => {
    const { router, api } = await openConfirm();
    api.on('GET /me', EXPIRED);
    api.on('GET /packages', EXPIRED);
    await request('/packages').catch(() => undefined);
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/login'));
    await waitFor(() => expect(box()).toBeNull());
  });

  it('只是换页签（地址里的参数变了），确认框不动', async () => {
    const path = '/packages/com.example/douyin-publisher/versions/1.2.0';
    stubApi({
      [`GET ${path}`]: makeVersion({ status: 'published' }),
      [`GET ${path}/changes`]: { base_version: null, permissions: [], files: [] },
    });
    const { router } = await openPage(path, REVIEWER);
    const close = vi.spyOn(ElMessageBox, 'close');
    await router.replace({ path, query: { tab: 'files' } });
    expect(router.currentRoute.value.query.tab).toBe('files');
    expect(close).not.toHaveBeenCalled();
    close.mockRestore();
  });
});
