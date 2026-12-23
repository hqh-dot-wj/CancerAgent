import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it } from 'vitest';
import { ADMIN, OWNER, Problem, REVIEWER, stubApi } from '@/testing';
import { holdReply } from '@/testing/flows';
import { useSessionStore } from './session';

const ME = 'GET /me';
const LOGIN = 'POST /auth/login';
const LOGOUT = 'POST /auth/logout';
const INPUT = { email: ADMIN.email, password: 'test-password-value-01' };

beforeEach(() => setActivePinia(createPinia()));

describe('退出', () => {
  it.each([
    ['网关报错', new Problem(502, 'BAD_GATEWAY')],
    ['服务器出错', new Problem(500, 'STORE_INTERNAL_ERROR')],
  ])('%s：没退成，还是登录着的，把错误交给调用的地方', async (_, reply) => {
    stubApi({ [LOGIN]: ADMIN, [LOGOUT]: reply });
    const session = useSessionStore();
    await session.login(INPUT);
    await expect(session.logout()).rejects.toMatchObject({ code: reply.code });
    expect(session.me?.id).toBe(ADMIN.id);
  });

  it('401 是会话已经没了，算退出', async () => {
    stubApi({ [LOGIN]: ADMIN, [LOGOUT]: new Problem(401, 'UNAUTHENTICATED') });
    const session = useSessionStore();
    await session.login(INPUT);
    await session.logout();
    expect(session.me).toBeNull();
    expect(session.loaded).toBe(true);
  });
});

describe('上一个会话的 /me 晚到', () => {
  it('退出以后才回来的，不把人写回来', async () => {
    const api = stubApi({ [LOGOUT]: () => undefined });
    const finish = holdReply(api, ME);
    const session = useSessionStore();
    const late = session.refresh();
    await session.logout();
    finish(OWNER);
    await late;
    expect(session.me).toBeNull();
  });

  it('换了人登录以后才回来的，不盖掉现在的人；这时再取 /me 是新的请求', async () => {
    const api = stubApi({ [LOGIN]: ADMIN });
    const finish = holdReply(api, ME);
    const session = useSessionStore();
    const late = session.refresh();
    await session.login(INPUT);
    api.on(ME, { ...ADMIN, display_name: '改了名' });
    await session.refresh();
    finish(OWNER);
    await late;
    expect(session.me).toMatchObject({ id: ADMIN.id, display_name: '改了名' });
  });

  it('说没登录的也一样，不把刚登录的人清掉', async () => {
    const api = stubApi({ [LOGIN]: ADMIN });
    const finish = holdReply(api, ME);
    const session = useSessionStore();
    const late = session.refresh();
    await session.login(INPUT);
    finish(new Problem(401, 'UNAUTHENTICATED'));
    await late;
    expect(session.me?.id).toBe(ADMIN.id);
  });
});

it('同时来的几次 refresh 共用一个请求', async () => {
  const api = stubApi({ [ME]: REVIEWER });
  const session = useSessionStore();
  await Promise.all([session.refresh(), session.refresh()]);
  await session.refresh();
  expect(api.sent(ME)).toHaveLength(2);
  expect(session.me?.id).toBe(REVIEWER.id);
});
