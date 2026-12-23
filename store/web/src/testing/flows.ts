/** 几个用例文件都要走的步骤：请求停在半路、关弹窗的几种办法、过期后重新登录 */
import { flushPromises } from '@vue/test-utils';
import { expect } from 'vitest';
import type { Me } from '@/api/types';
import { type ApiStub, clickButton, fillInput, waitFor } from './index';

/** 让一个接口先不回来；返回的函数让它回来，给 Problem 就是报错 */
export function holdReply(api: ApiStub, route: string): (reply?: unknown) => void {
  let finish: (reply: unknown) => void = () => undefined;
  api.on(route, () => new Promise((resolve) => (finish = resolve)));
  return (reply) => finish(reply);
}

/** 真的看得见。弹窗关掉以后还留在页面里，只是外层藏了起来 */
export function isShown(element: Element | null | undefined): boolean {
  let node = element instanceof HTMLElement ? element : null;
  while (node && node.style.display !== 'none') {
    node = node.parentElement;
  }
  return Boolean(element) && node === null;
}

/** 里面有这个输入框的弹窗 */
export function dialogWith(field: string): HTMLElement | null | undefined {
  return document.querySelector(`[name="${field}"]`)?.closest<HTMLElement>('.el-dialog');
}

/** 弹窗、确认框里的按钮；页面上可能有同名的，不能全页找 */
export function buttonIn(
  box: Element | null | undefined,
  text: string,
): HTMLButtonElement | undefined {
  return [...(box?.querySelectorAll('button') ?? [])].find(
    (button) => button.textContent?.trim() === text,
  );
}

/** 人能用来关弹窗、确认框的办法 */
export const WAYS_TO_CLOSE: [name: string, close: (box: Element | null | undefined) => void][] = [
  ['取消', (box) => buttonIn(box, '取消')?.click()],
  ['右上角', (box) => box?.querySelector<HTMLElement>('[class$="__headerbtn"]')?.click()],
  ['Esc', () => void document.dispatchEvent(new KeyboardEvent('keydown', { code: 'Escape' }))],
];

/** 会话过期到了登录页，用同一个或者另一个账号重新登录 */
export async function signInAgain(api: ApiStub, me: Me): Promise<void> {
  await waitFor(() => expect(document.querySelector('[name="password"]')).not.toBeNull());
  api.on('POST /auth/login', me);
  fillInput('email', me.email);
  fillInput('password', 'test-password-value-01');
  await flushPromises();
  clickButton('登录');
}
