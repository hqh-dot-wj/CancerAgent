import { flushPromises } from '@vue/test-utils';
import { expect, it } from 'vitest';
import {
  ADMIN,
  clickButton,
  fillInput,
  makePublisher,
  openPage,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';

const PUBLISHER = '/publishers/example-team';
const REVOKE = `POST ${PUBLISHER}/revoke`;

const errors = () =>
  [...document.querySelectorAll('.el-message--error')].map((item) => item.textContent?.trim());

it('吊销以后重新加载失败：旧的内容还在，弹一次提示', async () => {
  const api = stubApi({
    [`GET ${PUBLISHER}`]: makePublisher(),
    [`GET ${PUBLISHER}/namespaces`]: [],
    [REVOKE]: { versions: 1, rejected: 0 },
  });
  await openPage(PUBLISHER, ADMIN);
  await waitFor(() => expect(pageText()).toContain('吊销全部包'));
  api.on(`GET ${PUBLISHER}`, new Problem(500, 'STORE_INTERNAL_ERROR'));
  clickButton('吊销全部包');
  await waitFor(() => expect(document.querySelector('[name="note"]')).not.toBeNull());
  document.querySelector<HTMLInputElement>('.el-dialog .el-radio input')?.click();
  fillInput('note', '说明');
  await flushPromises();
  clickButton('吊销');
  await waitFor(() => expect(errors()).toEqual(['服务器出错了']));
  expect(api.sent(REVOKE)).toHaveLength(1);
  expect(document.querySelector('.page-header__title')?.textContent).toBe('示例团队');
  expect(document.querySelector('.publisher-detail__tabs')).not.toBeNull();
});
