import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { PublisherCreated } from '@/api/types';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  fillInput,
  findButton,
  makePublisher,
  openPage,
  pageOf,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const LIST = 'GET /publishers';
const CREATE = 'POST /publishers';
const UPDATE = 'PATCH /publishers/example-team';
const LINK = 'https://store.test/invitations/test-token-value-03';

const CREATED: PublisherCreated = {
  publisher: makePublisher({ name: 'new-team', display_name: '新团队' }),
  invitation: {
    id: 'inv_3',
    email: 'first@example.test',
    role: 'owner',
    created_at: '2026-12-23T02:00:00Z',
    expires_at: '2026-12-30T02:00:00Z',
    url: LINK,
  },
};

const messageBox = () => document.querySelector('.el-message-box');

async function openList(): Promise<ApiStub> {
  const api = stubApi({ [LIST]: pageOf([makePublisher()]) });
  await openPage('/publishers', ADMIN);
  await waitFor(() => expect(pageText()).toContain('示例团队'));
  return api;
}

async function fillForm(name: string, displayName: string, email: string): Promise<void> {
  fillInput('name', name);
  fillInput('display_name', displayName);
  fillInput('owner_email', email);
  await flushPromises();
}

describe('新建发布者', () => {
  async function openDialog(): Promise<ApiStub> {
    const api = await openList();
    clickButton('新建发布者');
    await waitFor(() => expect(document.querySelector('[name="owner_email"]')).not.toBeNull());
    return api;
  }

  it('建好以后显示一次负责人的邀请链接，列表重新加载', async () => {
    const api = await openDialog();
    expect(findButton('新建')?.disabled).toBe(true);
    api.on(CREATE, CREATED);
    api.on(LIST, pageOf([CREATED.publisher, makePublisher()]));
    await fillForm(' new-team ', ' 新团队 ', ' first@example.test ');
    clickButton('新建');
    await waitFor(() => expect(document.querySelector('.once-link__url')?.textContent).toBe(LINK));
    expect(api.sent(CREATE).map((call) => call.body)).toEqual([
      { name: 'new-team', display_name: '新团队', owner_email: 'first@example.test' },
    ]);
    expect(pageText()).toContain('链接只显示这一次');
    await waitFor(() => expect(document.querySelectorAll('.el-table__row')).toHaveLength(2));
  });

  it('格式不对的逐项说明，不提交', async () => {
    const api = await openDialog();
    await fillForm('New_Team', '新\u200B团队', 'first@example');
    clickButton('新建');
    await waitFor(() => expect(pageText()).toContain('只能用小写字母、数字和连字符'));
    expect(pageText()).toContain('不能有不可见字符');
    expect(pageText()).toContain('邮箱格式不对');
    expect(api.sent(CREATE)).toEqual([]);
  });

  it('标识被占用时留在弹窗里说明，填的不丢', async () => {
    const api = await openDialog();
    api.on(CREATE, new Problem(409, 'PUBLISHER_EXISTS'));
    await fillForm('example-team', '示例', 'first@example.test');
    clickButton('新建');
    await waitFor(() => expect(pageText()).toContain('这个标识已经被占用了'));
    expect(document.querySelector<HTMLInputElement>('[name="name"]')?.value).toBe('example-team');
    expect(document.querySelector('.once-link__url')).toBeNull();
  });
});

describe('停用和启用', () => {
  it('停用要先确认，写明后果；之后这一行变成启用', async () => {
    const api = await openList();
    const disabled = makePublisher({ status: 'disabled' });
    api.on(UPDATE, disabled);
    clickButton('停用');
    await waitFor(() => expect(messageBox()?.textContent).toContain('停用后它的账号只能查看'));
    expect(messageBox()?.textContent).toContain('已经发布的版本不受影响');
    clickButton('取消');
    await waitFor(() => expect(messageBox()).toBeNull());
    expect(api.sent(UPDATE)).toEqual([]);

    clickButton('停用');
    await waitFor(() => expect(messageBox()).not.toBeNull());
    api.on(LIST, pageOf([disabled]));
    messageBox()?.querySelector<HTMLButtonElement>('.el-button--danger')?.click();
    await waitFor(() => expect(findButton('启用')).toBeDefined());
    expect(api.sent(UPDATE).map((call) => call.body)).toEqual([{ status: 'disabled' }]);
    expect(document.querySelector('.el-table__row')?.textContent).toContain('已停用');
  });
});

it('没有这个发布者时说明，不显示空的详情', async () => {
  // 搜索是包含匹配：搜到名称里带这几个字的别的发布者，不能当成它
  stubApi({ [LIST]: pageOf([makePublisher({ name: 'example-team-2' })]) });
  await openPage('/publishers/example-team', ADMIN);
  await waitFor(() => expect(pageText()).toContain('发布者不存在'));
  expect(findButton('停用')).toBeUndefined();
});
