import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import {
  clickButton,
  fillInput,
  findButton,
  openPage,
  pageOf,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const PASSWORD = 'test-password-value-01';

async function signIn(): Promise<void> {
  fillInput('email', ' reviewer@store.test ');
  fillInput('password', PASSWORD);
  await flushPromises();
  clickButton('登录');
}

function field(name: string): HTMLInputElement | null {
  return document.querySelector(`[name="${name}"]`);
}

describe('LoginView', () => {
  it('邮箱和密码都填了才能提交', async () => {
    stubApi();
    await openPage('/login');
    expect(findButton('登录')?.disabled).toBe(true);
    fillInput('email', 'reviewer@store.test');
    await flushPromises();
    expect(findButton('登录')?.disabled).toBe(true);
    fillInput('password', PASSWORD);
    await flushPromises();
    expect(findButton('登录')?.disabled).toBe(false);
  });

  it('没绑两步验证的一步就登录，回到原来要去的地址', async () => {
    const api = stubApi({ 'POST /auth/login': REVIEWER, 'GET /packages': pageOf([]) });
    const { router } = await openPage('/login?redirect=/packages?q=tool');
    await signIn();
    await waitFor(() => expect(router.currentRoute.value.fullPath).toBe('/packages?q=tool'));
    expect(api.sent('POST /auth/login').map((call) => call.body)).toEqual([
      { email: 'reviewer@store.test', password: PASSWORD },
    ]);
  });

  it('绑过的分两步：第二步只填验证码，连同邮箱和密码一起重新提交', async () => {
    const api = stubApi({
      'POST /auth/login': new Problem(401, 'TOTP_REQUIRED'),
      'GET /reviews': pageOf([]),
    });
    const { router } = await openPage('/login');
    await signIn();
    await waitFor(() => expect(field('totp_code')).not.toBeNull());
    expect(field('password')).toBeNull();
    // 要验证码不是错误，不显示报错
    expect(document.querySelector('.el-alert')).toBeNull();
    expect(findButton('登录')?.disabled).toBe(true);

    api.on('POST /auth/login', REVIEWER);
    fillInput('totp_code', '123456');
    await flushPromises();
    clickButton('登录');
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/reviews'));
    expect(api.sent('POST /auth/login').at(-1)?.body).toEqual({
      email: 'reviewer@store.test',
      password: PASSWORD,
      totp_code: '123456',
    });
  });

  it('验证码不对：留在第二步，清空重填', async () => {
    const api = stubApi({ 'POST /auth/login': new Problem(401, 'TOTP_REQUIRED') });
    const { router } = await openPage('/login');
    await signIn();
    await waitFor(() => expect(field('totp_code')).not.toBeNull());
    api.on('POST /auth/login', new Problem(401, 'TOTP_INVALID'));
    fillInput('totp_code', '000000');
    await flushPromises();
    clickButton('登录');
    await waitFor(() => expect(pageText()).toContain('验证码不正确'));
    expect(field('totp_code')?.value).toBe('');
    expect(router.currentRoute.value.path).toBe('/login');
  });

  it('第二步时密码不再有效（锁定、改了密码）：回到第一步并说明原因', async () => {
    const api = stubApi({ 'POST /auth/login': new Problem(401, 'TOTP_REQUIRED') });
    await openPage('/login');
    await signIn();
    await waitFor(() => expect(field('totp_code')).not.toBeNull());
    api.on('POST /auth/login', new Problem(401, 'LOGIN_FAILED'));
    fillInput('totp_code', '123456');
    await flushPromises();
    clickButton('登录');
    await waitFor(() => expect(pageText()).toContain('邮箱或密码不正确'));
    expect(field('password')).not.toBeNull();
  });

  it('不接受跳到站外的地址', async () => {
    stubApi({ 'POST /auth/login': REVIEWER, 'GET /reviews': pageOf([]) });
    const { router } = await openPage('/login?redirect=//other.example.test/x');
    await signIn();
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/reviews'));
  });

  it('连不上服务器时说是网络问题', async () => {
    await openPage('/login');
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('Failed to fetch')));
    await signIn();
    await waitFor(() => expect(pageText()).toContain('连不上服务器'));
  });
});
