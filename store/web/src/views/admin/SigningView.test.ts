import { flushPromises } from '@vue/test-utils';
import { describe, expect, it, vi } from 'vitest';
import type { SigningRole, SigningStatus } from '@/api/types';
import { POLL_INTERVAL_MS } from '@/composables/usePolling';
import {
  ADMIN,
  type ApiStub,
  clickButton,
  openPage,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const STATUS = 'GET /admin/signing';
const RESIGN = 'POST /admin/signing/resign';
const HOUR_MS = 3_600_000;
const KEY_ID = '0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0';

/** 离现在这么多小时以后过期的角色 */
function makeRole(role: SigningRole['role'], hours: number): SigningRole {
  return {
    role,
    version: 3,
    signed_at: '2026-12-22T02:00:00Z',
    expires_at: new Date(Date.now() + hours * HOUR_MS).toISOString(),
    threshold: 1,
    key_ids: [KEY_ID],
  };
}

function makeStatus(overrides: Partial<SigningStatus> = {}): SigningStatus {
  return {
    roles: [
      makeRole('root', 24 * 300),
      makeRole('targets', 24 * 5),
      makeRole('snapshot', 24 * 6),
      makeRole('timestamp', -1),
    ],
    pending_changes: 0,
    busy: false,
    last_error: null,
    ...overrides,
  };
}

const rowTexts = () =>
  [...document.querySelectorAll('.el-table__row')].map((row) => row.textContent);

async function openSigning(status: SigningStatus): Promise<ApiStub> {
  const api = stubApi({ [STATUS]: status });
  await openPage('/signing', ADMIN);
  await waitFor(() => expect(document.querySelectorAll('.el-table__row')).toHaveLength(4));
  return api;
}

describe('SigningView', () => {
  it('该重签了还没重签的标快过期，过了期的标已过期；密钥 ID 能复制全的', async () => {
    await openSigning(makeStatus());
    const [root, targets, snapshot, timestamp] = rowTexts();
    expect(root).not.toMatch(/快过期|已过期/);
    expect(targets).toContain('快过期');
    expect(snapshot).not.toMatch(/快过期|已过期/);
    expect(timestamp).toContain('已过期');
    expect(root).toContain('1 / 1');
    expect(document.querySelector('.signing__key [title]')?.getAttribute('title')).toBe(KEY_ID);
  });

  it('有变动等着发布时写明几项并自动刷新，发布完停下', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const api = await openSigning(makeStatus({ pending_changes: 2, busy: true }));
    expect(pageText()).toContain('2 项变动等待发布');
    api.on(STATUS, makeStatus());
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    await waitFor(() => expect(pageText()).not.toContain('等待发布'));
    const settled = api.sent(STATUS).length;
    await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 5);
    expect(api.sent(STATUS)).toHaveLength(settled);
  });

  it('显示最近一次失败的原因；立即重签只投递一次任务', async () => {
    const api = await openSigning(makeStatus({ last_error: '签名时连不上对象存储' }));
    expect(document.querySelector('.el-alert')?.textContent).toContain('签名时连不上对象存储');
    api.on(RESIGN, makeStatus({ busy: true }));
    clickButton('立即重签');
    await waitFor(() => expect(pageText()).toContain('已提交重签'));
    expect(api.sent(RESIGN)).toHaveLength(1);
    // 任务在跑、但没有等着发布的变动
    expect(pageText()).not.toContain('等待发布');
    expect(document.querySelector('.page-header .is-loading')).not.toBeNull();
  });

  it('自动刷新失败：旧的内容还在，连着失败只提示一次，好了以后又失败才再提示', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const api = await openSigning(makeStatus({ pending_changes: 2 }));
    const errors = () => [...document.querySelectorAll('.el-message--error')];
    const refresh = async (reply: object) => {
      const before = api.sent(STATUS).length;
      api.on(STATUS, reply);
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
      expect(api.sent(STATUS)).toHaveLength(before + 1);
      await flushPromises();
    };
    const failure = new Problem(500, 'STORE_INTERNAL_ERROR');
    await refresh(failure);
    await refresh(failure);
    await refresh(failure);
    expect(errors().map((item) => item.textContent)).toEqual(['服务器出错了']);
    expect(rowTexts()).toHaveLength(4);
    expect(pageText()).toContain('2 项变动等待发布');

    await refresh(makeStatus({ pending_changes: 1 }));
    expect(pageText()).toContain('1 项变动等待发布');
    expect(errors()).toHaveLength(1);
    await refresh(failure);
    expect(errors()).toHaveLength(2);
  });

  it('加载不出来时说明原因，能重试', async () => {
    const api = stubApi({ [STATUS]: new Problem(500, 'STORE_INTERNAL_ERROR') });
    await openPage('/signing', ADMIN);
    await waitFor(() => expect(pageText()).toContain('服务器出错了'));
    api.on(STATUS, makeStatus());
    clickButton('重试');
    await waitFor(() => expect(rowTexts()).toHaveLength(4));
  });
});
