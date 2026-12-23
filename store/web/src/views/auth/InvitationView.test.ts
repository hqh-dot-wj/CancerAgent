import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { InvitationInfo } from '@/api/types';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  fillInput,
  findButton,
  openPage,
  type Page,
  pageOf,
  pageText,
  Problem,
  PUBLISHER_REF,
  stubApi,
  waitFor,
} from '@/testing';

const PATH = '/invitations/test-token-value-04';
const PASSWORD = 'test-password-value-01';
const INFO: InvitationInfo = {
  publisher: PUBLISHER_REF,
  email: 'new@example.test',
  role: 'member',
  expires_at: '2099-01-01T00:00:00Z',
};

async function openInvitation(me: 'unknown' | null = null): Promise<Page & { api: ApiStub }> {
  const api = stubApi({ [`GET ${PATH}`]: INFO });
  const page = await openPage(PATH, me);
  await waitFor(() => expect(findButton('接受邀请')).toBeDefined());
  return { ...page, api };
}

async function fillForm(name: string, password = PASSWORD): Promise<void> {
  fillInput('display_name', name);
  fillInput('new_password', password);
  fillInput('new_password_again', password);
  await flushPromises();
}

describe('InvitationView', () => {
  it('写明加入谁、用哪个邮箱；填好姓名和密码，接受后去登录', async () => {
    const { api, router } = await openInvitation();
    expect(pageText()).toContain('加入 示例团队');
    expect(pageText()).toContain('new@example.test');
    api.on(`POST ${PATH}/accept`, () => undefined);
    await fillForm(' 陈五 ');
    clickButton('接受邀请');
    await waitFor(() => expect(router.currentRoute.value.path).toBe('/login'));
    expect(api.sent(`POST ${PATH}/accept`).map((call) => call.body)).toEqual([
      { display_name: '陈五', password: PASSWORD },
    ]);
  });

  it.each([
    ['退出成功', () => undefined],
    ['退不出去', () => new Problem(502, 'BAD_GATEWAY')],
  ])('浏览器里还登录着别的账号：先退出它，再到登录页（%s）', async (_, reply) => {
    const { api, router } = await openInvitation('unknown');
    api.on('GET /me', ADMIN);
    api.on('GET /reviews', pageOf([]));
    api.on('POST /auth/logout', reply);
    api.on(`POST ${PATH}/accept`, () => undefined);
    await fillForm('陈五');
    clickButton('接受邀请');
    await waitFor(() => expect(router.currentRoute.value.path).not.toBe(PATH));
    expect(router.currentRoute.value.fullPath).toBe('/login');
    await waitFor(() => expect(findButton('登录')).toBeDefined());
    expect(pageText()).toContain('已加入，请登录');
    expect(pageText()).not.toContain(ADMIN.display_name);
    expect(api.sent('POST /auth/logout')).toHaveLength(1);
  });

  it('姓名里有看不见的字符、密码太短时不提交', async () => {
    const { api } = await openInvitation();
    await fillForm('陈\u200B五', 'short');
    clickButton('接受邀请');
    await waitFor(() => expect(pageText()).toContain('不能有不可见字符'));
    expect(pageText()).toContain('至少 12 位');
    expect(api.sent(`POST ${PATH}/accept`)).toEqual([]);
  });

  it('发布者停用、邮箱已有账号时说明原因，留在这一页', async () => {
    const { api, router } = await openInvitation();
    api.on(`POST ${PATH}/accept`, new Problem(403, 'PUBLISHER_DISABLED'));
    await fillForm('陈五');
    clickButton('接受邀请');
    await waitFor(() => expect(pageText()).toContain('发布者已停用'));
    api.on(`POST ${PATH}/accept`, new Problem(409, 'EMAIL_TAKEN'));
    clickButton('接受邀请');
    await waitFor(() => expect(pageText()).toContain('这个邮箱已经有账号了'));
    expect(router.currentRoute.value.path).toBe(PATH);
  });

  it('链接失效时只说明，没有表单', async () => {
    stubApi({ [`GET ${PATH}`]: new Problem(404, 'LINK_INVALID') });
    await openPage(PATH);
    await waitFor(() => expect(pageText()).toContain('链接无效或者已经过期'));
    expect(document.querySelector('form')).toBeNull();
  });
});
