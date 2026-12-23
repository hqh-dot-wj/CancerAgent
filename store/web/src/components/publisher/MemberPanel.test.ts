import { describe, expect, it } from 'vitest';
import type { Members } from '@/api/types';
import { MEMBER, openPage, OWNER, pageText, Problem, stubApi, waitFor } from '@/testing';

const LIST = 'GET /publishers/example-team/members';
const REMOVE = `DELETE /publishers/example-team/members/${MEMBER.id}`;
const FOUND: Members = {
  members: [
    {
      account_id: MEMBER.id,
      display_name: MEMBER.display_name,
      email: MEMBER.email,
      role: 'member',
      created_at: '2026-10-08T02:00:00Z',
    },
  ],
  invitations: [],
};

const row = () => document.querySelector('.el-table__row');
const errors = () =>
  [...document.querySelectorAll('.el-message--error')].map((item) => item.textContent?.trim());

describe('MemberPanel', () => {
  it('移除以后重新加载失败：表里的还在，弹一次提示', async () => {
    const api = stubApi({ [LIST]: FOUND, [REMOVE]: () => undefined });
    await openPage('/members', OWNER);
    await waitFor(() => expect(row()?.textContent).toContain(MEMBER.email));
    api.on(LIST, new Problem(500, 'STORE_INTERNAL_ERROR'));
    row()?.querySelector('button')?.click();
    const confirm = () =>
      document.querySelector<HTMLButtonElement>('.el-message-box .el-button--danger');
    await waitFor(() => expect(confirm()).not.toBeNull());
    confirm()?.click();
    await waitFor(() => expect(errors()).toEqual(['服务器出错了']));
    expect(api.sent(REMOVE)).toHaveLength(1);
    expect(row()?.textContent).toContain(MEMBER.email);
  });

  it('一次都没加载出来的，原因写在表里，不另外弹提示', async () => {
    stubApi({ [LIST]: new Problem(500, 'STORE_INTERNAL_ERROR') });
    await openPage('/members', OWNER);
    await waitFor(() => expect(pageText()).toContain('服务器出错了'));
    expect(errors()).toEqual([]);
  });
});
