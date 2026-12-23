import { describe, expect, it } from 'vitest';
import {
  clickButton,
  findButton,
  makeBrief,
  makePackage,
  openPage,
  OWNER,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const PACKAGE = '/packages/com.example/douyin-publisher';
const WITHDRAW = `POST ${PACKAGE}/versions/1.2.0/withdraw`;

const errors = () =>
  [...document.querySelectorAll('.el-message--error')].map((item) => item.textContent?.trim());

describe('PackageDetailView', () => {
  it('撤回以后重新加载失败：版本表还在，弹一次提示', async () => {
    const api = stubApi({
      [`GET ${PACKAGE}`]: makePackage({ versions: [makeBrief({ status: 'published' })] }),
      [WITHDRAW]: makeBrief({ status: 'published', pending_status: 'withdrawn' }),
    });
    await openPage(PACKAGE, OWNER);
    await waitFor(() => expect(findButton('撤回')).toBeDefined());
    api.on(`GET ${PACKAGE}`, new Problem(500, 'STORE_INTERNAL_ERROR'));
    clickButton('撤回');
    const confirm = () =>
      document.querySelector<HTMLButtonElement>('.el-message-box .el-button--danger');
    await waitFor(() => expect(confirm()).not.toBeNull());
    confirm()?.click();
    await waitFor(() => expect(errors()).toEqual(['服务器出错了']));
    expect(api.sent(WITHDRAW)).toHaveLength(1);
    expect(document.querySelector('.el-table__row')?.textContent).toContain('1.2.0');
  });

  it('一次都没加载出来的，原因写在页面上，不另外弹提示', async () => {
    const api = stubApi({ [`GET ${PACKAGE}`]: new Problem(500, 'STORE_INTERNAL_ERROR') });
    await openPage(PACKAGE, OWNER);
    await waitFor(() => expect(pageText()).toContain('服务器出错了'));
    clickButton('重试');
    await waitFor(() => expect(api.sent(`GET ${PACKAGE}`)).toHaveLength(2));
    await waitFor(() => expect(findButton('重试')).toBeDefined());
    expect(errors()).toEqual([]);
  });
});
