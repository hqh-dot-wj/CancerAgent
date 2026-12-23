import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import type { Me, Namespace } from '@/api/types';
import { POLL_INTERVAL_MS } from '@/composables/usePolling';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  DISABLED_OWNER,
  fillInput,
  findButton,
  makeNamespace,
  makePublisher,
  openPage,
  OWNER,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const LIST = 'GET /publishers/example-team/namespaces';
const CLAIM = 'POST /publishers/example-team/namespaces';
const VERIFY = 'POST /namespaces/com.example/verify';
const REVOKE = 'DELETE /namespaces/com.example';

const card = () => document.querySelector('.namespace-card');

async function openNamespaces(items: Namespace[], me: Me = OWNER): Promise<ApiStub> {
  const api = stubApi({ [LIST]: items });
  await openPage('/namespaces', me);
  await waitFor(() => expect(api.sent(LIST)).toHaveLength(1));
  await waitFor(() => expect(card() ?? document.querySelector('.empty-state')).not.toBeNull());
  return api;
}

describe('验证', () => {
  it('没验证的写明要加的 TXT 记录；点验证以后自动等结果，通过了就不再显示记录', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const api = await openNamespaces([makeNamespace()]);
    expect(card()?.textContent).toContain('待验证');
    expect(card()?.textContent).toContain('_agentpkg-challenge.example.com');
    expect(card()?.textContent).toContain('agentpkg-verification=test-token-value-01');

    api.on(VERIFY, makeNamespace({ verifying: true }));
    api.on(LIST, [makeNamespace({ verifying: true })]);
    clickButton('验证');
    await waitFor(() => expect(card()?.textContent).toContain('验证中'));
    expect(findButton('验证')).toBeUndefined();

    const verified = makeNamespace({ status: 'verified', verified_at: '2026-12-23T02:00:00Z' });
    api.on(LIST, [verified]);
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    await waitFor(() => expect(card()?.textContent).toContain('已验证'));
    expect(card()?.textContent).not.toContain('agentpkg-verification');
    const settled = api.sent(LIST).length;
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    expect(api.sent(LIST)).toHaveLength(settled);
  });

  it('没通过的显示后端给的原因，只当文字；能再验证', async () => {
    const reason = '_agentpkg-challenge.example.com 的 TXT 记录是 <b>别的值</b>';
    await openNamespaces([makeNamespace({ last_error: reason })]);
    expect(card()?.textContent).toContain(reason);
    expect(card()?.querySelector('b')).toBeNull();
    expect(findButton('验证')).toBeDefined();
  });

  it('到期没验证的写已过期，用同一个名称重新申领', async () => {
    const api = await openNamespaces([makeNamespace({ expires_at: '2026-12-01T00:00:00Z' })]);
    expect(card()?.textContent).toContain('已过期');
    expect(findButton('验证')).toBeUndefined();
    api.on(CLAIM, makeNamespace());
    api.on(LIST, [makeNamespace()]);
    clickButton('重新申领');
    await waitFor(() => expect(card()?.textContent).toContain('待验证'));
    expect(api.sent(CLAIM)[0]?.body).toEqual({ namespace: 'com.example' });
  });
});

describe('申领', () => {
  it('不能申领时原因写在输入框下面，改好以后再提交', async () => {
    const api = await openNamespaces([]);
    expect(pageText()).toContain('暂无命名空间');
    clickButton('申领命名空间');
    await waitFor(() => expect(document.querySelector('[name="namespace"]')).not.toBeNull());
    expect(findButton('申领')?.disabled).toBe(true);
    api.on(CLAIM, new Problem(409, 'NAMESPACE_TAKEN'));
    fillInput('namespace', ' com.example ');
    await flushPromises();
    clickButton('申领');
    await waitFor(() =>
      expect(document.querySelector('.el-dialog .el-form-item__error')?.textContent).toContain(
        '这个命名空间已经属于别的发布者',
      ),
    );

    api.on(CLAIM, makeNamespace({ name: 'com.example.tools' }));
    api.on(LIST, [makeNamespace({ name: 'com.example.tools' })]);
    fillInput('namespace', 'com.example.tools');
    await flushPromises();
    clickButton('申领');
    await waitFor(() => expect(card()?.textContent).toContain('com.example.tools'));
    expect(api.sent(CLAIM).map((call) => call.body)).toEqual([
      { namespace: 'com.example' },
      { namespace: 'com.example.tools' },
    ]);
  });

  it('发布者停用以后只能看：没有申领、验证、重新申领', async () => {
    const expired = makeNamespace({ name: 'com.old', expires_at: '2026-12-01T00:00:00Z' });
    await openNamespaces([makeNamespace(), expired], DISABLED_OWNER);
    expect(document.querySelectorAll('.namespace-card')).toHaveLength(2);
    for (const action of ['申领命名空间', '验证', '重新申领']) {
      expect(findButton(action), action).toBeUndefined();
    }
  });
});

describe('仓库管理员', () => {
  async function openAsAdmin(items: Namespace[]): Promise<ApiStub> {
    const api = stubApi({ 'GET /publishers/example-team': makePublisher(), [LIST]: items });
    await openPage('/publishers/example-team', ADMIN);
    await waitFor(() => expect(card()).not.toBeNull());
    return api;
  }

  it('收回要先确认，写明后果；取消就不提交', async () => {
    const api = await openAsAdmin([makeNamespace({ status: 'verified' })]);
    api.on(REVOKE, makeNamespace({ status: 'revoked' }));
    clickButton('收回');
    const box = () => document.querySelector('.el-message-box');
    await waitFor(() => expect(box()?.textContent).toContain('收回后不能再上传它下面的包'));
    expect(box()?.textContent).toContain('收回 com.example');
    clickButton('取消');
    await waitFor(() => expect(box()).toBeNull());
    expect(api.sent(REVOKE)).toEqual([]);

    clickButton('收回');
    await waitFor(() => expect(box()).not.toBeNull());
    api.on(LIST, [makeNamespace({ status: 'revoked' })]);
    box()?.querySelector<HTMLButtonElement>('.el-button--danger')?.click();
    await waitFor(() => expect(card()?.textContent).toContain('已收回'));
    expect(api.sent(REVOKE)).toHaveLength(1);
    expect(card()?.querySelector('button')).toBeNull();
  });

  it('分配的直接生效；验证是发布者的事，管理员没有', async () => {
    const api = await openAsAdmin([makeNamespace()]);
    expect(findButton('验证')).toBeUndefined();
    clickButton('分配命名空间');
    await waitFor(() => expect(document.querySelector('[name="namespace"]')).not.toBeNull());
    const assigned = makeNamespace({ name: 'org.store', status: 'verified' });
    api.on(CLAIM, assigned);
    api.on(LIST, [makeNamespace(), assigned]);
    fillInput('namespace', 'org.store');
    await flushPromises();
    clickButton('分配');
    await waitFor(() => expect(document.querySelectorAll('.namespace-card')).toHaveLength(2));
    expect(api.sent(CLAIM)[0]?.body).toEqual({ namespace: 'org.store' });
    expect(pageText()).toContain('已分配');
  });
});
