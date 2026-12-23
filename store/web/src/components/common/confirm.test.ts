import { flushPromises } from '@vue/test-utils';
import { ElMessageBox } from 'element-plus';
import { describe, expect, it, vi } from 'vitest';
import { clickButton, findButton, pageText, waitFor } from '@/testing';
import { buttonIn, WAYS_TO_CLOSE } from '@/testing/flows';
import { confirmThenRun } from './confirm';

const OPTIONS = {
  title: '停用 周二',
  message: '停用后这个账号马上退出登录。',
  confirmText: '停用',
  danger: true,
};

const box = () => document.querySelector('.el-message-box');

/** 点了确认，请求还没回来。closed 在框关掉以后调用 */
async function startSubmit() {
  let finish: () => void = () => undefined;
  let fail: (error: unknown) => void = () => undefined;
  const action = vi.fn(
    () =>
      new Promise<void>((resolve, reject) => {
        finish = resolve;
        fail = reject;
      }),
  );
  const closed = vi.fn();
  void confirmThenRun(OPTIONS, action).then(closed);
  await waitFor(() => expect(findButton('停用')).toBeDefined());
  clickButton('停用');
  await waitFor(() => expect(action).toHaveBeenCalledTimes(1));
  return { closed, finish, fail };
}

describe('确认框，提交途中', () => {
  it.each(WAYS_TO_CLOSE)('%s关不掉，提交完自己关', async (_, close) => {
    const { closed, finish } = await startSubmit();
    close(box());
    await flushPromises();
    expect(closed).not.toHaveBeenCalled();
    finish();
    await waitFor(() => expect(box()).toBeNull());
    expect(closed).toHaveBeenCalledTimes(1);
  });

  it('确认按钮显示加载，取消是不可用的样子', async () => {
    await startSubmit();
    expect(buttonIn(box(), '停用')?.classList).toContain('is-loading');
    expect(buttonIn(box(), '取消')?.classList).toContain('is-disabled');
  });

  it('换了页面、框被关掉的，失败照样提示', async () => {
    const { fail } = await startSubmit();
    ElMessageBox.close();
    await waitFor(() => expect(box()).toBeNull());
    fail(new TypeError('Failed to fetch'));
    await waitFor(() => expect(pageText()).toContain('连不上服务器'));
  });
});

it.each(WAYS_TO_CLOSE)('还没提交的，%s就关，不执行', async (_, close) => {
  const action = vi.fn(() => Promise.resolve());
  void confirmThenRun(OPTIONS, action);
  await waitFor(() => expect(findButton('停用')).toBeDefined());
  close(box());
  await waitFor(() => expect(box()).toBeNull());
  expect(action).not.toHaveBeenCalled();
});
