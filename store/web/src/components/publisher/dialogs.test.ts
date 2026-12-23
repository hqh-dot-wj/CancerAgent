import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { InvitationCreated, Me } from '@/api/types';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  fillInput,
  findButton,
  makePublisher,
  openPage,
  OWNER,
  type Page,
  pageOf,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';
import { buttonIn, dialogWith, holdReply, isShown, WAYS_TO_CLOSE } from '@/testing/flows';

interface DialogCase {
  me: Me;
  path: string;
  /** 打开弹窗的按钮 */
  open: string;
  fields: Record<string, string>;
  submit: string;
  route: string;
}

const LINK = 'https://store.test/invitations/test-token-value-05';
const INVITATION: InvitationCreated = {
  id: 'inv_5',
  email: 'new@example.test',
  role: 'owner',
  created_at: '2026-12-23T02:00:00Z',
  expires_at: '2026-12-30T02:00:00Z',
  url: LINK,
};

const INVITE: DialogCase = {
  me: OWNER,
  path: '/members',
  open: '邀请成员',
  fields: { email: INVITATION.email },
  submit: '生成邀请链接',
  route: 'POST /publishers/example-team/invitations',
};
const CREATE: DialogCase = {
  me: ADMIN,
  path: '/publishers',
  open: '新建发布者',
  fields: { name: 'new-team', display_name: '新团队', owner_email: INVITATION.email },
  submit: '新建',
  route: 'POST /publishers',
};
const CLAIM: DialogCase = {
  me: OWNER,
  path: '/namespaces',
  open: '申领命名空间',
  fields: { namespace: 'com.example.tools' },
  submit: '申领',
  route: 'POST /publishers/example-team/namespaces',
};
const CASES: [string, DialogCase][] = [
  ['邀请成员', INVITE],
  ['新建发布者', CREATE],
  ['申领命名空间', CLAIM],
];

type Opened = Page & {
  api: ApiStub;
  dialog: () => HTMLElement | null | undefined;
};
type Started = Opened & { finish: (reply?: unknown) => void };

/** 打开弹窗，填好 */
async function openFilled(item: DialogCase): Promise<Opened> {
  const api = stubApi({
    'GET /publishers': pageOf([makePublisher()]),
    'GET /publishers/example-team/members': { members: [], invitations: [] },
    'GET /publishers/example-team/namespaces': [],
  });
  const page = await openPage(item.path, item.me);
  const dialog = () => dialogWith(Object.keys(item.fields)[0] ?? '');
  await waitFor(() => expect(findButton(item.open)).toBeDefined());
  clickButton(item.open);
  await waitFor(() => expect(isShown(dialog())).toBe(true));
  for (const [name, value] of Object.entries(item.fields)) {
    fillInput(name, value);
  }
  await flushPromises();
  return { ...page, api, dialog };
}

/** 填好、点了提交，请求还没回来 */
async function startSubmit(item: DialogCase): Promise<Started> {
  const opened = await openFilled(item);
  const finish = holdReply(opened.api, item.route);
  buttonIn(opened.dialog(), item.submit)?.click();
  await waitFor(() => expect(opened.api.sent(item.route)).toHaveLength(1));
  return { ...opened, finish };
}

describe.each(CASES)('%s', (_, item) => {
  it.each(WAYS_TO_CLOSE)('提交途中，%s关不掉弹窗', async (__, close) => {
    const { dialog } = await startSubmit(item);
    close(dialog());
    await flushPromises();
    expect(isShown(dialog())).toBe(true);
  });

  it('提交途中按钮显示加载；失败写在弹窗里，这时又能关了', async () => {
    const { dialog, finish } = await startSubmit(item);
    expect(buttonIn(dialog(), item.submit)?.classList).toContain('is-loading');
    expect(buttonIn(dialog(), '取消')?.disabled).toBe(true);
    finish(new Problem(403, 'PUBLISHER_DISABLED'));
    await waitFor(() => expect(dialog()?.textContent).toContain('发布者已停用'));
    buttonIn(dialog(), '取消')?.click();
    await waitFor(() => expect(isShown(dialog())).toBe(false));
  });

  it('提交途中离开了页面，失败改用消息提示', async () => {
    const { router, finish } = await startSubmit(item);
    await router.push('/account');
    finish(new Problem(503, 'STORE_INTERNAL_ERROR'));
    await waitFor(() =>
      expect(document.querySelector('.el-message--error')?.textContent).toContain('服务器出错了'),
    );
  });
});

describe('粘贴来的邮箱', () => {
  it.each([
    ['邀请成员', INVITE, 'email'],
    ['新建发布者', CREATE, 'owner_email'],
  ] as const)('%s：带着看不见的字符，指出来，不提交', async (_, item, field) => {
    const { api, dialog } = await openFilled(item);
    fillInput(field, `new\u200B@example.test`);
    await flushPromises();
    buttonIn(dialog(), item.submit)?.click();
    await waitFor(() => expect(dialog()?.textContent).toContain('不能有不可见字符'));
    expect(api.sent(item.route)).toEqual([]);
  });
});

describe('只给一次的邀请链接', () => {
  it.each([
    ['邀请成员', INVITE, INVITATION],
    ['新建发布者', CREATE, { publisher: makePublisher(), invitation: INVITATION }],
  ] as const)('%s的途中离开了页面：说明链接没显示出来，要重新邀请', async (_, item, reply) => {
    const { router, finish } = await startSubmit(item);
    await router.push('/account');
    finish(reply);
    await waitFor(() =>
      expect(document.querySelector('.el-message')?.textContent).toContain(
        '给 new@example.test 的邀请链接没来得及显示',
      ),
    );
    expect(pageText()).not.toContain(LINK);
  });
});
