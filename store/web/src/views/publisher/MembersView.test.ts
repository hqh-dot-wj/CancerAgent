import { flushPromises } from '@vue/test-utils';
import { afterEach, describe, expect, it } from 'vitest';
import type { InvitationCreated, Me, Members } from '@/api/types';
import { setI18nLocale } from '@/plugins/i18n';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  DISABLED_OWNER,
  fillInput,
  findButton,
  makePublisher,
  MEMBER,
  openPage,
  OWNER,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const BASE = '/publishers/example-team';
const LIST = `GET ${BASE}/members`;
const INVITE = `POST ${BASE}/invitations`;
const LINK = 'https://store.test/invitations/test-token-value-02';

const FOUND: Members = {
  members: [OWNER, MEMBER].map((me) => ({
    account_id: me.id,
    display_name: me.display_name,
    email: me.email,
    role: me.publisher?.role ?? 'member',
    created_at: '2026-10-08T02:00:00Z',
  })),
  invitations: [
    {
      id: 'inv_1',
      email: 'new@example.test',
      role: 'member',
      created_at: '2026-12-20T02:00:00Z',
      expires_at: '2026-12-27T02:00:00Z',
    },
  ],
};
const CREATED: InvitationCreated = {
  id: 'inv_2',
  email: 'second@example.test',
  role: 'owner',
  created_at: '2026-12-23T02:00:00Z',
  expires_at: '2026-12-30T02:00:00Z',
  url: LINK,
};

/** 表里某个邮箱那一行 */
function rowOf(email: string): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.el-table__row')].find((row) =>
    row.textContent?.includes(email),
  );
}

const actionsOf = (email: string) =>
  [...(rowOf(email)?.querySelectorAll('button') ?? [])].map((button) => button.textContent?.trim());
const messageBox = () => document.querySelector('.el-message-box');
const linkDialog = () =>
  document.querySelector('.once-link__url')?.closest<HTMLElement>('.el-overlay');

async function openMembers(me: Me = OWNER): Promise<ApiStub> {
  const api = stubApi({ [LIST]: FOUND });
  await openPage('/members', me);
  await waitFor(() => expect(rowOf(OWNER.email)).toBeDefined());
  return api;
}

/** 点行内的按钮，等确认框出来，再点里面的确认 */
async function confirmInRow(email: string, warning: string): Promise<void> {
  rowOf(email)?.querySelector('button')?.click();
  await waitFor(() => expect(messageBox()?.textContent).toContain(warning));
  messageBox()?.querySelector<HTMLButtonElement>('.el-button--danger')?.click();
  await waitFor(() => expect(messageBox()).toBeNull());
}

describe('负责人', () => {
  it('能移除别人、作废邀请，不能移除自己', async () => {
    await openMembers();
    expect(actionsOf(OWNER.email)).toEqual([]);
    expect(actionsOf(MEMBER.email)).toEqual(['移除']);
    expect(actionsOf('new@example.test')).toEqual(['作废']);
    expect(rowOf('new@example.test')?.textContent).toContain('待接受');
  });

  it('移除要先确认，写明后果；成功后重新加载', async () => {
    const api = await openMembers();
    const route = `DELETE ${BASE}/members/${MEMBER.id}`;
    api.on(route, () => undefined);
    api.on(LIST, { ...FOUND, members: FOUND.members.slice(0, 1) });
    await confirmInRow(MEMBER.email, '马上退出登录；它发出的邀请一起作废');
    await waitFor(() => expect(rowOf(MEMBER.email)).toBeUndefined());
    expect(api.sent(route)).toHaveLength(1);
  });

  it('移除不了时说明原因，列表照样跟上', async () => {
    const api = await openMembers();
    api.on(`DELETE ${BASE}/members/${MEMBER.id}`, new Problem(409, 'LAST_OWNER'));
    await confirmInRow(MEMBER.email, '移除后');
    expect(pageText()).toContain('不能移除最后一个负责人');
    await waitFor(() => expect(api.sent(LIST)).toHaveLength(2));
    expect(rowOf(MEMBER.email)).toBeDefined();
  });

  it('作废邀请要先确认，写明链接不能再用', async () => {
    const api = await openMembers();
    api.on(`DELETE ${BASE}/invitations/inv_1`, () => undefined);
    api.on(LIST, { ...FOUND, invitations: [] });
    await confirmInRow('new@example.test', '已经发出去的链接不能再用');
    await waitFor(() => expect(rowOf('new@example.test')).toBeUndefined());
  });

  it('邀请以后链接显示一次；邮箱格式不对时不提交', async () => {
    const api = await openMembers();
    clickButton('邀请成员');
    await waitFor(() => expect(document.querySelector('[name="email"]')).not.toBeNull());
    fillInput('email', 'second@example');
    await flushPromises();
    clickButton('生成邀请链接');
    await waitFor(() => expect(pageText()).toContain('邮箱格式不对'));
    expect(api.sent(INVITE)).toEqual([]);

    api.on(INVITE, CREATED);
    fillInput('email', 'second@example.test');
    document.querySelector<HTMLInputElement>('.el-dialog input[value="owner"]')?.click();
    await flushPromises();
    clickButton('生成邀请链接');
    await waitFor(() => expect(document.querySelector('.once-link__url')?.textContent).toBe(LINK));
    expect(api.sent(INVITE).map((call) => call.body)).toEqual([
      { email: 'second@example.test', role: 'owner' },
    ]);
    expect(pageText()).toContain('链接只显示这一次');
    // 列表已经重新加载，里面没有链接
    expect(api.sent(LIST)).toHaveLength(2);
    clickButton('关闭');
    await waitFor(() => expect(linkDialog()?.style.display).toBe('none'));
  });

  it('发布者停用以后只能看', async () => {
    await openMembers(DISABLED_OWNER);
    expect(findButton('邀请成员')).toBeUndefined();
    expect(actionsOf(MEMBER.email)).toEqual([]);
    expect(actionsOf('new@example.test')).toEqual([]);
  });
});

describe('仓库管理员', () => {
  it('只能邀请负责人、作废邀请，不能移除成员；发布者停用以后也一样', async () => {
    const api = stubApi({
      'GET /publishers/example-team': makePublisher({ status: 'disabled' }),
      [`GET ${BASE}/namespaces`]: [],
      [LIST]: FOUND,
      [INVITE]: CREATED,
    });
    await openPage(BASE, ADMIN);
    await waitFor(() => expect(document.querySelector('#tab-members')).not.toBeNull());
    document.querySelector<HTMLElement>('#tab-members')?.click();
    await waitFor(() => expect(rowOf(MEMBER.email)).toBeDefined());
    expect(actionsOf(MEMBER.email)).toEqual([]);
    expect(actionsOf('new@example.test')).toEqual(['作废']);

    clickButton('邀请负责人');
    await waitFor(() => expect(document.querySelector('[name="email"]')).not.toBeNull());
    expect(document.querySelector('.el-dialog input[type="radio"]')).toBeNull();
    fillInput('email', 'second@example.test');
    await flushPromises();
    clickButton('生成邀请链接');
    await waitFor(() => expect(document.querySelector('.once-link__url')?.textContent).toBe(LINK));
    expect(api.sent(INVITE)[0]?.body).toEqual({ email: 'second@example.test', role: 'owner' });
  });
});

describe('英文界面', () => {
  afterEach(() => setI18nLocale('zh-CN'));

  const boxButtons = () =>
    [...document.querySelectorAll('.el-message-box__btns button')].map((button) =>
      button.textContent?.trim(),
    );

  it('作废邀请的确认框：执行的和放弃的两个按钮不能同名', async () => {
    setI18nLocale('en');
    await openMembers();
    rowOf('new@example.test')?.querySelector('button')?.click();
    await waitFor(() => expect(boxButtons()).toEqual(['Cancel', 'Cancel invitation']));
  });

  it('移除成员写明这个账号发出的邀请也没用了', async () => {
    setI18nLocale('en');
    await openMembers();
    rowOf(MEMBER.email)?.querySelector('button')?.click();
    await waitFor(() =>
      expect(messageBox()?.textContent).toContain('Invitations they sent will stop working too.'),
    );
  });
});
