import { afterEach, describe, expect, it } from 'vitest';
import { setI18nLocale } from '@/plugins/i18n';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  findButton,
  makeAccount,
  openPage,
  OWNER,
  pageOf,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const LIST = 'GET /admin/accounts';
const DISABLE = `POST /admin/accounts/${OWNER.id}/disable`;
const messageBox = () => document.querySelector('.el-message-box');
const rows = () => [...document.querySelectorAll<HTMLElement>('.el-table__row')];

async function openList(): Promise<ApiStub> {
  const api = stubApi({ [LIST]: pageOf([makeAccount(ADMIN), makeAccount()]) });
  await openPage('/accounts', ADMIN);
  await waitFor(() => expect(rows()).toHaveLength(2));
  return api;
}

async function disableOwner(): Promise<void> {
  clickButton('停用');
  await waitFor(() => expect(messageBox()?.textContent).toContain('马上退出登录，不能再登录'));
  expect(messageBox()?.textContent).toContain('它发出的邀请一起作废');
  messageBox()?.querySelector<HTMLButtonElement>('.el-button--danger')?.click();
  await waitFor(() => expect(messageBox()).toBeNull());
}

afterEach(() => setI18nLocale('zh-CN'));

describe('AccountListView', () => {
  it('仓库人员写角色，发布者写属于哪个发布者；自己那行不能停用', async () => {
    await openList();
    const [self, owner] = rows();
    expect(self?.textContent).toContain('仓库管理员');
    expect(self?.querySelector('button')).toBeNull();
    expect(owner?.textContent).toContain('示例团队 负责人');
    expect(owner?.querySelector('button')?.textContent?.trim()).toBe('停用');
  });

  it('停用要先确认，写明后果；之后这一行变成启用', async () => {
    const api = await openList();
    const disabled = makeAccount({ status: 'disabled' });
    api.on(DISABLE, disabled);
    api.on(LIST, pageOf([makeAccount(ADMIN), disabled]));
    await disableOwner();
    await waitFor(() => expect(findButton('启用')).toBeDefined());
    expect(api.sent(DISABLE)).toHaveLength(1);
  });

  it('英文界面的停用确认里也写明邀请一起作废', async () => {
    setI18nLocale('en');
    await openList();
    clickButton('Disable');
    await waitFor(() =>
      expect(messageBox()?.textContent).toContain('Invitations it sent will stop working too.'),
    );
  });

  it('停用不了时说明原因，列表照样跟上', async () => {
    const api = await openList();
    api.on(DISABLE, new Problem(409, 'LAST_ADMIN'));
    await disableOwner();
    expect(pageText()).toContain('不能停用最后一个仓库管理员');
    await waitFor(() => expect(api.sent(LIST)).toHaveLength(2));
  });
});
