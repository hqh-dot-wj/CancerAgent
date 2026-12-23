import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { AccountLink } from '@/api/types';
import {
  ADMIN,
  clickButton,
  fillInput,
  findButton,
  openPage,
  pageOf,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const PATH = '/links/test-token-value-01';
const API = '/account-links/test-token-value-01';
const PASSWORD = 'test-password-value-01';
const SECRET = 'JBSWY3DPEHPK3PXP';
const TOTP = {
  secret: SECRET,
  otpauth_uri: `otpauth://totp/store:reviewer@store.test?secret=${SECRET}&issuer=store`,
};

function makeLink(overrides: Partial<AccountLink> = {}): AccountLink {
  return {
    email: 'reviewer@store.test',
    display_name: '吴三',
    purpose: 'setup',
    totp: 'none',
    expires_at: '2099-01-01T00:00:00Z',
    ...overrides,
  };
}

async function fillPasswords(first = PASSWORD, second = first): Promise<void> {
  fillInput('new_password', first);
  fillInput('new_password_again', second);
  await flushPromises();
}

describe('AccountLinkView', () => {
  it('仓库人员第一次设密码要一起绑两步验证：二维码在本地画，密钥不发给别处', async () => {
    const api = stubApi({
      [`GET ${API}`]: makeLink({ totp: 'setup' }),
      [`POST ${API}/totp`]: TOTP,
      [`POST ${API}/accept`]: () => undefined,
    });
    const { router } = await openPage(PATH);
    await waitFor(() => expect(pageText()).toContain(SECRET));
    const path = document.querySelector('.totp-secret__qr path')?.getAttribute('d') ?? '';
    expect(path).toMatch(/^M\d+ \d+h1v1h-1z/);
    expect(document.querySelector('img')).toBeNull();

    await fillPasswords();
    expect(findButton('保存')?.disabled).toBe(true);
    fillInput('totp_code', '123456');
    await flushPromises();
    clickButton('保存');
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/login'));
    expect(api.sent(`POST ${API}/accept`)[0]?.body).toEqual({
      password: PASSWORD,
      totp_code: '123456',
    });
    // 密钥只出现在后端给的响应里，没有带进任何请求
    expect(api.calls.map((call) => `${call.method} ${call.path}`)).toEqual([
      `GET ${API}`,
      `POST ${API}/totp`,
      `POST ${API}/accept`,
    ]);
  });

  it('发布者重置密码不用验证码', async () => {
    const api = stubApi({
      [`GET ${API}`]: makeLink({ purpose: 'reset' }),
      [`POST ${API}/accept`]: () => undefined,
    });
    const { router } = await openPage(PATH);
    await waitFor(() => expect(pageText()).toContain('重置密码'));
    expect(document.querySelector('[name="totp_code"]')).toBeNull();
    await fillPasswords();
    clickButton('保存');
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/login'));
    expect(api.sent(`POST ${API}/accept`)[0]?.body).toEqual({ password: PASSWORD });
  });

  it('浏览器里还登录着别的账号：设好密码先退出它，再到登录页', async () => {
    const api = stubApi({
      [`GET ${API}`]: makeLink(),
      [`POST ${API}/accept`]: () => undefined,
      'POST /auth/logout': () => undefined,
      'GET /me': ADMIN,
      'GET /reviews': pageOf([]),
    });
    const { router } = await openPage(PATH, 'unknown');
    await waitFor(() => expect(findButton('保存')).toBeDefined());
    await fillPasswords();
    clickButton('保存');
    await waitFor(() => expect(router.currentRoute.value.path).not.toBe(PATH));
    expect(router.currentRoute.value.fullPath).toBe('/login');
    expect(pageText()).toContain('密码已保存，请登录');
    expect(api.sent('POST /auth/logout')).toHaveLength(1);
  });

  it('绑过的重置密码要填现在的验证码，不再给密钥', async () => {
    const api = stubApi({
      [`GET ${API}`]: makeLink({ purpose: 'reset', totp: 'verify' }),
      [`POST ${API}/accept`]: new Problem(401, 'TOTP_INVALID'),
    });
    await openPage(PATH);
    await waitFor(() => expect(findButton('保存')).toBeDefined());
    await fillPasswords();
    fillInput('totp_code', '000000');
    await flushPromises();
    clickButton('保存');
    await waitFor(() => expect(pageText()).toContain('验证码不正确'));
    expect(document.querySelector<HTMLInputElement>('[name="totp_code"]')?.value).toBe('');
    expect(api.sent(`POST ${API}/totp`)).toEqual([]);
  });

  it('密码太短、两次不一样时不提交', async () => {
    const api = stubApi({ [`GET ${API}`]: makeLink() });
    await openPage(PATH);
    await waitFor(() => expect(findButton('保存')).toBeDefined());
    await fillPasswords('short');
    clickButton('保存');
    await waitFor(() => expect(pageText()).toContain('至少 12 位'));
    await fillPasswords(PASSWORD, `${PASSWORD}x`);
    clickButton('保存');
    await waitFor(() => expect(pageText()).toContain('两次输入的密码不一样'));
    expect(api.sent(`POST ${API}/accept`)).toEqual([]);
  });

  it('链接用过了或者过期了，只说明，没有表单', async () => {
    stubApi({ [`GET ${API}`]: new Problem(404, 'LINK_INVALID') });
    await openPage(PATH);
    await waitFor(() => expect(pageText()).toContain('链接无效或者已经过期'));
    expect(document.querySelector('form')).toBeNull();
    expect(findButton('重试')).toBeUndefined();
  });
});
