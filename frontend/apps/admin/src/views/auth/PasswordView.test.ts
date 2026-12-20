import { afterEach, describe, expect, it, vi } from 'vitest';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import { ROUTE_NAMES } from '@/router/routes';
import { findByText, flush, mount, unmountAll } from '@/testing';
import PasswordView from './PasswordView.vue';

const Blank = { render: () => null };

async function passwordRoute(): Promise<Router> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: ROUTE_NAMES.home, component: Blank },
      { path: '/login', name: ROUTE_NAMES.login, component: Blank },
      { path: '/password', name: ROUTE_NAMES.password, component: Blank },
    ],
  });
  await router.push('/password');
  return router;
}

async function open(mustChangePassword: boolean) {
  const router = await passwordRoute();
  const mounted = mount(PasswordView, {}, { mustChangePassword }, { router });
  await flush();
  return { ...mounted, router };
}

describe('PasswordView', () => {
  afterEach(() => {
    unmountAll();
    vi.restoreAllMocks();
  });

  it('offers sign out instead of cancel when the password must be changed', async () => {
    const { session, router } = await open(true);
    const logout = vi.spyOn(session, 'logout').mockResolvedValue();

    expect(findByText('取消')).toBeUndefined();
    findByText('退出登录')?.click();
    await flush();

    expect(logout).toHaveBeenCalledTimes(1);
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.login);
  });

  it('can be cancelled when the change is voluntary', async () => {
    await open(false);

    expect(findByText('取消')).toBeDefined();
    expect(findByText('退出登录')).toBeUndefined();
  });
});
