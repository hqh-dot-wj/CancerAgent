import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { Me } from '@/api/types';
import {
  type ApiStub,
  clickButton,
  fillInput,
  findButton,
  openPage,
  OWNER,
  type Page,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';

const START = 'POST /auth/totp';
const CONFIRM = 'POST /auth/totp/confirm';
const PASSWORD = 'test-password-value-01';
const SECRET = 'JBSWY3DPEHPK3PXP';
const TOTP = {
  secret: SECRET,
  otpauth_uri: `otpauth://totp/store:owner@example.test?secret=${SECRET}&issuer=store`,
};

const valueOf = (name: string) =>
  document.querySelector<HTMLInputElement>(`.el-dialog [name="${name}"]`)?.value;

async function openAccount(me: Me): Promise<Page & { api: ApiStub }> {
  const api = stubApi({ 'GET /me': me });
  return { ...(await openPage('/account', me)), api };
}

async function openDialog(me: Me, action: string): Promise<ApiStub> {
  const { api } = await openAccount(me);
  await waitFor(() => expect(findButton(action)).toBeDefined());
  clickButton(action);
  await waitFor(() => expect(document.querySelector('[name="password"]')).not.toBeNull());
  return api;
}

describe('绑定两步验证', () => {
  it('先验密码才给密钥；密码不对时说明原因，不当成会话过期', async () => {
    const api = await openDialog(OWNER, '绑定');
    expect(pageText()).not.toContain(SECRET);
    api.on(START, new Problem(401, 'PASSWORD_INVALID'));
    fillInput('password', 'test-wrong-value-01');
    await flushPromises();
    clickButton('下一步');
    await waitFor(() => expect(pageText()).toContain('密码不正确'));

    api.on(START, TOTP);
    fillInput('password', PASSWORD);
    await flushPromises();
    clickButton('下一步');
    await waitFor(() => expect(document.querySelector('.totp-secret__qr path')).not.toBeNull());
    expect(pageText()).toContain(SECRET);
    expect(api.sent(START).at(-1)?.body).toEqual({ password: PASSWORD });
  });

  it('填对新的验证码才算绑好，状态跟着变', async () => {
    const api = await openDialog(OWNER, '绑定');
    api.on(START, TOTP);
    fillInput('password', PASSWORD);
    await flushPromises();
    clickButton('下一步');
    await waitFor(() => expect(findButton('确认')?.disabled).toBe(true));
    api.on(CONFIRM, new Problem(401, 'TOTP_INVALID'));
    fillInput('totp_code', '000000');
    await flushPromises();
    clickButton('确认');
    await waitFor(() => expect(pageText()).toContain('验证码不正确'));
    // 清空重填，密钥还是刚才那个，不用重新扫
    expect(valueOf('totp_code')).toBe('');
    expect(pageText()).toContain(SECRET);

    api.on(CONFIRM, () => undefined);
    api.on('GET /me', { ...OWNER, totp_enabled: true });
    fillInput('totp_code', '123456');
    await flushPromises();
    clickButton('确认');
    await waitFor(() => expect(findButton('换绑')).toBeDefined());
    expect(api.sent(START)).toHaveLength(1);
    // 关掉以后密钥不留在页面里
    expect(pageText()).not.toContain(SECRET);
  });

  it('换绑还要现在的验证码；输错太多次时说明', async () => {
    const api = await openDialog(REVIEWER, '换绑');
    fillInput('password', PASSWORD);
    await flushPromises();
    expect(findButton('下一步')?.disabled).toBe(true);
    api.on(START, new Problem(429, 'LOGIN_LOCKED'));
    fillInput('totp_code', '12a34b56');
    await flushPromises();
    clickButton('下一步');
    await waitFor(() => expect(pageText()).toContain('输错的次数太多'));
    expect(api.sent(START)[0]?.body).toEqual({ password: PASSWORD, totp_code: '123456' });
  });
});

it('退出登录：回登录页，再打开别的页面要重新登录', async () => {
  const { api, router } = await openAccount(OWNER);
  await waitFor(() => expect(pageText()).toContain(OWNER.email));
  api.on('POST /auth/logout', () => undefined);
  api.on('GET /me', new Problem(401, 'UNAUTHENTICATED'));
  document.querySelector<HTMLButtonElement>('.account .page-header button')?.click();
  await waitFor(() => expect(router.currentRoute.value.path).toBe('/login'));
  expect(api.sent('POST /auth/logout')).toHaveLength(1);
  // 自己退出的，登录页不说登录过期
  await waitFor(() => expect(findButton('登录')).toBeDefined());
  expect(pageText()).not.toContain('过期');
  await router.push('/packages');
  expect(router.currentRoute.value.path).toBe('/login');
});

it.each([
  ['网关报错', () => new Problem(502, 'BAD_GATEWAY')],
  [
    '断网',
    () => {
      throw new TypeError('Failed to fetch');
    },
  ],
])('没退成（%s）：留在原页并提示，还能再点', async (_, reply) => {
  const { api, router } = await openAccount(OWNER);
  await waitFor(() => expect(findButton('退出登录')).toBeDefined());
  api.on('POST /auth/logout', reply);
  clickButton('退出登录');
  await waitFor(() =>
    expect(document.querySelector('.el-message--error')?.textContent).toContain('退出失败'),
  );
  expect(router.currentRoute.value.path).toBe('/account');
  expect(pageText()).toContain(OWNER.email);

  api.on('POST /auth/logout', () => undefined);
  clickButton('退出登录');
  await waitFor(() => expect(router.currentRoute.value.path).toBe('/login'));
});
