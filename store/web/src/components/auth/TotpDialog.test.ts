import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import {
  clickButton,
  fillInput,
  findButton,
  openPage,
  OWNER,
  type Page,
  pageOf,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';
import { buttonIn, dialogWith, holdReply, isShown, WAYS_TO_CLOSE } from '@/testing/flows';

const START = 'POST /auth/totp';
const SECRET = 'JBSWY3DPEHPK3PXP';
const TOTP = {
  secret: SECRET,
  otpauth_uri: `otpauth://totp/store:owner@example.test?secret=${SECRET}&issuer=store`,
};

const dialog = () => dialogWith('password') ?? dialogWith('totp_code');

/** 填了密码、点了下一步，密钥还没回来 */
async function startSubmit(): Promise<Page & { finish: (reply?: unknown) => void }> {
  const api = stubApi({ 'GET /me': OWNER, 'GET /packages': pageOf([]) });
  const page = await openPage('/account', OWNER);
  await waitFor(() => expect(findButton('绑定')).toBeDefined());
  clickButton('绑定');
  await waitFor(() => expect(isShown(dialog())).toBe(true));
  fillInput('password', 'test-password-value-01');
  await flushPromises();
  const finish = holdReply(api, START);
  clickButton('下一步');
  await waitFor(() => expect(api.sent(START)).toHaveLength(1));
  return { ...page, finish };
}

describe('绑定两步验证，提交途中', () => {
  it.each(WAYS_TO_CLOSE)('%s关不掉弹窗，密钥回来了照常显示', async (_, close) => {
    const { finish } = await startSubmit();
    close(dialog());
    await flushPromises();
    expect(isShown(dialog())).toBe(true);
    finish(TOTP);
    await waitFor(() => expect(dialog()?.textContent).toContain(SECRET));
    // 回来以后又能关了，关掉就不留在页面里
    buttonIn(dialog(), '取消')?.click();
    await waitFor(() => expect(document.body.textContent).not.toContain(SECRET));
  });

  it('离开了页面，失败改用消息提示', async () => {
    const { router, finish } = await startSubmit();
    await router.push('/packages');
    finish(new Problem(429, 'LOGIN_LOCKED'));
    await waitFor(() =>
      expect(document.querySelector('.el-message--error')?.textContent).toContain('输错的次数太多'),
    );
  });
});
