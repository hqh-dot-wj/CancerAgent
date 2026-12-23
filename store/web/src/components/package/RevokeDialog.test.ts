import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import type { VersionDetail } from '@/api/types';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  fillInput,
  findButton,
  makeBrief,
  makePackage,
  makePublisher,
  makeVersion,
  openPage,
  OWNER,
  type Page,
  pageText,
  Problem,
  REVIEWER,
  stubApi,
  waitFor,
} from '@/testing';
import { holdReply, isShown, signInAgain, WAYS_TO_CLOSE } from '@/testing/flows';

const PACKAGE = '/packages/com.example/douyin-publisher';
const VERSION = `${PACKAGE}/versions/1.2.0`;

function dialog(): HTMLElement | undefined {
  return [...document.querySelectorAll<HTMLElement>('.el-dialog')].find((item) =>
    item.querySelector('[name="note"]'),
  );
}

function submitButton(): HTMLButtonElement | null | undefined {
  return dialog()?.querySelector<HTMLButtonElement>('.el-dialog__footer .el-button--danger');
}

const noteText = () => dialog()?.querySelector<HTMLTextAreaElement>('[name="note"]')?.value;
const reasonText = () => dialog()?.querySelector('.el-radio.is-checked')?.textContent?.trim();
const messageText = () => document.querySelector('.el-message')?.textContent;

function chooseReason(text: string): void {
  const labels = [...(dialog()?.querySelectorAll('.el-radio') ?? [])];
  const label = labels.find((item) => item.textContent?.trim() === text);
  label?.querySelector('input')?.click();
}

async function fill(reason: string, note: string): Promise<void> {
  chooseReason(reason);
  fillInput('note', note);
  await flushPromises();
}

async function openVersion(
  overrides: Partial<VersionDetail>,
  me = REVIEWER,
): Promise<ApiStub & Page> {
  const api = stubApi({
    [`GET ${VERSION}`]: makeVersion(overrides),
    [`GET ${VERSION}/changes`]: { base_version: null, permissions: [], files: [] },
  });
  const page = await openPage(VERSION, me);
  await waitFor(() => expect(document.querySelector('.version-facts')).not.toBeNull());
  return { ...api, ...page };
}

describe('吊销一个版本', () => {
  const ROUTE = `POST ${VERSION}/revoke`;

  async function openDialog(): Promise<ApiStub & Page> {
    const page = await openVersion({ status: 'published' });
    clickButton('吊销');
    await waitFor(() => expect(submitButton()).toBeDefined());
    return page;
  }

  /** 填好、点了吊销，请求还没回来 */
  async function startSubmit() {
    const page = await openDialog();
    await fill('恶意', '说明');
    const finish = holdReply(page, ROUTE);
    submitButton()?.click();
    await waitFor(() => expect(page.sent(ROUTE)).toHaveLength(1));
    return { ...page, finish };
  }

  it('写明吊销的是哪个、后果是什么', async () => {
    await openDialog();
    const text = dialog()?.textContent;
    expect(text).toContain('com.example/douyin-publisher 1.2.0');
    expect(text).toContain('已安装这个版本的平台会在下次同步时停用它，不能撤销');
  });

  it('选了原因、填了说明才能提交，只写空格不算', async () => {
    await openDialog();
    expect(submitButton()?.disabled).toBe(true);
    chooseReason('有漏洞');
    await flushPromises();
    expect(submitButton()?.disabled).toBe(true);
    await fill('有漏洞', '   ');
    expect(submitButton()?.disabled).toBe(true);
    await fill('有漏洞', '请升级到 1.2.1');
    expect(submitButton()?.disabled).toBe(false);
  });

  it('提交原因和说明，然后重新加载，显示吊销中', async () => {
    const api = await openDialog();
    api.on(ROUTE, { versions: 1, rejected: 0 });
    api.on(`GET ${VERSION}`, makeVersion({ status: 'published', pending_status: 'revoked' }));
    await fill('有漏洞', ' 请升级到 1.2.1 ');
    submitButton()?.click();
    await waitFor(() => expect(pageText()).toContain('已提交吊销，共 1 个版本'));
    await waitFor(() => expect(pageText()).toContain('吊销中'));
    expect(api.sent(ROUTE).map((call) => call.body)).toEqual([
      { reason: 'vulnerability', note: '请升级到 1.2.1' },
    ]);
  });

  it('失败时留在弹窗里说明原因，填的不丢', async () => {
    const api = await openDialog();
    api.on(ROUTE, new Problem(409, 'VERSION_STATUS_INVALID'));
    await fill('违规', '说明');
    submitButton()?.click();
    await waitFor(() => expect(dialog()?.textContent).toContain('版本的状态已经变了'));
    expect(dialog()?.querySelector<HTMLTextAreaElement>('[name="note"]')?.value).toBe('说明');
    expect(api.sent(`GET ${VERSION}`)).toHaveLength(1);
  });

  it.each(WAYS_TO_CLOSE)('提交途中，%s关不掉弹窗，失败了看得到原因', async (_, close) => {
    const { finish } = await startSubmit();
    expect(submitButton()?.classList).toContain('is-loading');
    close(dialog());
    await flushPromises();
    expect(isShown(dialog())).toBe(true);
    finish(new Problem(503, 'STORE_INTERNAL_ERROR'));
    await waitFor(() => expect(dialog()?.textContent).toContain('服务器出错了'));
    expect(isShown(dialog())).toBe(true);
  });

  it('提交途中离开了页面，失败改用消息提示', async () => {
    const { router, finish } = await startSubmit();
    await router.push('/account');
    finish(new Problem(503, 'STORE_INTERNAL_ERROR'));
    await waitFor(() => expect(messageText()).toContain('服务器出错了'));
  });

  it('提交时会话过期：重新登录回来，选的、写的还在；吊销成功以后就清掉', async () => {
    const page = await openDialog();
    page.on('GET /me', new Problem(401, 'UNAUTHENTICATED'));
    page.on(ROUTE, new Problem(401, 'UNAUTHENTICATED'));
    await fill('有漏洞', '请升级到 1.2.1');
    submitButton()?.click();
    await waitFor(() => expect(page.router.currentRoute.value.path).toBe('/login'));
    await signInAgain(page, REVIEWER);
    await waitFor(() => expect(document.querySelector('.version-facts')).not.toBeNull());
    clickButton('吊销');
    await waitFor(() => expect(noteText()).toBe('请升级到 1.2.1'));
    expect(reasonText()).toBe('有漏洞');

    page.on(ROUTE, { versions: 1, rejected: 0 });
    submitButton()?.click();
    await waitFor(() => expect(isShown(dialog())).toBe(false));
    clickButton('吊销');
    await waitFor(() => expect(isShown(dialog())).toBe(true));
    expect(noteText()).toBe('');
    expect(reasonText()).toBeUndefined();
  });

  it('发布者看不到吊销，也没有弹窗', async () => {
    await openVersion({ status: 'published' }, OWNER);
    expect(pageText()).not.toContain('吊销');
  });

  it('吊销以后写明原因、说明和是谁吊销的，说明只当文字', async () => {
    await openVersion({
      status: 'revoked',
      revocation: {
        reason: 'policy',
        note: '第一行\n<b>第二行</b>',
        revoked_by: { id: ADMIN.id, display_name: '郑四' },
        revoked_at: '2026-12-10T08:00:00Z',
      },
    });
    const alert = document.querySelector('.version-facts .el-alert');
    expect(alert?.textContent).toContain('已吊销：违规');
    expect(alert?.textContent).toContain('第一行\n<b>第二行</b>');
    expect(alert?.textContent).toContain('郑四');
    expect(alert?.querySelector('b')).toBeNull();
  });
});

describe('吊销整个包、整个发布者', () => {
  const PUBLISHER = '/publishers/example-team';

  async function openPackage(): Promise<ApiStub & Page> {
    const api = stubApi({
      [`GET ${PACKAGE}`]: makePackage({ versions: [makeBrief({ status: 'published' })] }),
    });
    const page = await openPage(PACKAGE, REVIEWER);
    await waitFor(() => expect(pageText()).toContain('吊销全部版本'));
    clickButton('吊销全部版本');
    await waitFor(() => expect(submitButton()).toBeDefined());
    return { ...api, ...page };
  }

  async function openPublisher(): Promise<ApiStub> {
    const api = stubApi({
      [`GET ${PUBLISHER}`]: makePublisher(),
      [`GET ${PUBLISHER}/namespaces`]: [],
    });
    await openPage(PUBLISHER, ADMIN);
    await waitFor(() => expect(pageText()).toContain('吊销全部包'));
    clickButton('吊销全部包');
    await waitFor(() => expect(submitButton()).toBeDefined());
    return api;
  }

  it('在包详情里吊销全部版本', async () => {
    const api = await openPackage();
    api.on(`POST ${PACKAGE}/revoke`, { versions: 1, rejected: 0 });
    expect(dialog()?.textContent).toContain('还没走完流程的版本直接驳回');
    await fill('恶意', '说明');
    submitButton()?.click();
    await waitFor(() => expect(messageText()).toBe('已提交吊销，共 1 个版本'));
    expect(api.sent(`POST ${PACKAGE}/revoke`).map((call) => call.body)).toEqual([
      { reason: 'malicious', note: '说明' },
    ]);
  });

  it.each([
    [{ versions: 2, rejected: 1 }, '已提交吊销 2 个版本，驳回 1 个没走完流程的版本'],
    [{ versions: 0, rejected: 3 }, '已提交吊销 0 个版本，驳回 3 个没走完流程的版本'],
    [{ versions: 0, rejected: 0 }, '没有可吊销的版本'],
  ])('整个包，结果是 %j', async (result, text) => {
    const api = await openPackage();
    api.on(`POST ${PACKAGE}/revoke`, result);
    await fill('违规', '说明');
    submitButton()?.click();
    await waitFor(() => expect(messageText()).toBe(text));
  });

  it('整个发布者：警告写明没走完流程的直接驳回，提示写明发布者停用了', async () => {
    const api = await openPublisher();
    const warning = dialog()?.querySelector('.el-alert')?.textContent;
    expect(warning).toContain('发布者同时停用');
    expect(warning).toContain('还没走完流程的版本直接驳回');
    // 名下只有没走完流程的版本：一个都没吊销，但是停用、驳回都做了，不能说成「没有可吊销的」
    api.on(`POST ${PUBLISHER}/revoke`, { versions: 0, rejected: 2 });
    await fill('法律要求', '说明');
    submitButton()?.click();
    await waitFor(() =>
      expect(messageText()).toBe('发布者已停用，已提交吊销 0 个版本，驳回 2 个没走完流程的版本'),
    );
    expect(document.querySelector('.el-message--success')).not.toBeNull();
    // 发布者的状态变了，要重新取
    await waitFor(() => expect(api.sent(`GET ${PUBLISHER}`)).toHaveLength(2));
  });

  it('没提交的说明按对象记着：换一个包是空的，回到原来那个还在', async () => {
    const other = '/packages/com.example/other-tool';
    const page = await openPackage();
    page.on(
      `GET ${other}`,
      makePackage({ id: 'com.example/other-tool', versions: [makeBrief({ status: 'published' })] }),
    );
    await fill('恶意', '只说这一个包');
    await page.router.push(other);
    await waitFor(() => expect(findButton('吊销全部版本')).toBeDefined());
    clickButton('吊销全部版本');
    await waitFor(() => expect(dialog()?.textContent).toContain('com.example/other-tool'));
    expect(noteText()).toBe('');

    await page.router.push(PACKAGE);
    await waitFor(() => expect(findButton('吊销全部版本')).toBeDefined());
    clickButton('吊销全部版本');
    await waitFor(() => expect(noteText()).toBe('只说这一个包'));
  });
});
