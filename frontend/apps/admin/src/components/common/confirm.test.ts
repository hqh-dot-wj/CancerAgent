import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, unmountAll } from '@/testing';
import { confirmed, confirmThenRun } from './confirm';

const OPTIONS = { title: '删除部门', message: '删除后无法恢复', confirmText: '删除', danger: true };

function box(): HTMLElement {
  return document.querySelector('.el-message-box') as HTMLElement;
}

function button(text: string): HTMLElement {
  const found = findByText(text, 'button', box());
  expect(found).toBeDefined();
  return found as HTMLElement;
}

afterEach(unmountAll);

describe('confirmed', () => {
  it('resolves true on confirm and shows the risk in the box', async () => {
    const answer = confirmed(OPTIONS);
    await flush();
    expect(box().textContent).toContain('删除后无法恢复');
    button('删除').click();
    await expect(answer).resolves.toBe(true);
  });

  it('resolves false on cancel', async () => {
    const answer = confirmed(OPTIONS);
    await flush();
    button('取消').click();
    await expect(answer).resolves.toBe(false);
  });

  it('paints the confirm button red for dangerous actions', async () => {
    void confirmed(OPTIONS);
    await flush();
    expect(button('删除').classList).toContain('el-button--danger');
  });

  it('keeps the confirm button primary otherwise', async () => {
    void confirmed({ ...OPTIONS, danger: false, confirmText: '添加' });
    await flush();
    expect(button('添加').classList).toContain('el-button--primary');
  });
});

describe('confirmThenRun', () => {
  it('keeps the box open with a loading button until the action settles', async () => {
    let finish = (): void => undefined;
    const action = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    const closed = confirmThenRun(OPTIONS, action);
    await flush();
    button('删除').click();
    await flush();

    expect(action).toHaveBeenCalledTimes(1);
    expect(button('删除').classList).toContain('is-loading');
    finish();
    await closed;
  });

  it('hands a failure to onError and still closes', async () => {
    const failure = new Error('boom');
    const onError = vi.fn();
    const closed = confirmThenRun(OPTIONS, () => Promise.reject(failure), onError);
    await flush();
    button('删除').click();
    await closed;
    expect(onError).toHaveBeenCalledWith(failure);
  });

  it('does not run the action when cancelled', async () => {
    const action = vi.fn(() => Promise.resolve());
    const closed = confirmThenRun(OPTIONS, action);
    await flush();
    button('取消').click();
    await closed;
    expect(action).not.toHaveBeenCalled();
  });
});
