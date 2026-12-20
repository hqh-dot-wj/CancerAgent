import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { type App, computed, createApp, h, nextTick, ref, type VNodeChild } from 'vue';
import { Can, createAuthPlugin, useCan } from './can';
import { defineSessionStore } from './session';
import { fakeApi, makeMe } from './test-utils';
import type { AuthSession } from './types';

let apps: App[] = [];

function appWith(session: AuthSession, render: () => VNodeChild = () => null): App {
  // 根组件用渲染函数（函数式组件），一个文件里不再定义多个组件
  const app = createApp(() => render());
  app.use(createAuthPlugin(() => session));
  apps.push(app);
  return app;
}

function mount(render: () => VNodeChild, session: AuthSession): HTMLElement {
  const el = document.createElement('div');
  appWith(session, render).mount(el);
  return el;
}

async function signedIn(permissions: string[], isSuperAdmin = false) {
  const { api, state } = fakeApi(makeMe({ permissions, is_super_admin: isSuperAdmin }));
  const session = defineSessionStore(api)();
  await session.fetchMe();
  return { session, state };
}

describe('<Can>', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  afterEach(() => {
    apps.forEach((app) => app.unmount());
    apps = [];
  });

  it('renders the slot when the permission is held', async () => {
    const { session } = await signedIn(['iam.user.create']);
    const el = mount(() => h(Can, { perm: 'iam.user.create' }, () => h('button', '新建')), session);
    expect(el.innerHTML).toBe('<button>新建</button>');
  });

  it('renders nothing without the permission', async () => {
    const { session } = await signedIn(['iam.user.read']);
    const el = mount(() => h(Can, { perm: 'iam.user.create' }, () => h('button', '新建')), session);
    expect(el.querySelector('button')).toBeNull();
  });

  it('checks resource actions', async () => {
    const { session } = await signedIn([]);
    const el = mount(
      () =>
        h('div', [
          h(Can, { actions: ['view', 'edit'], action: 'edit' }, () => h('i', 'edit')),
          h(Can, { actions: ['view'], action: 'grant' }, () => h('i', 'grant')),
          h(Can, { actions: null, action: 'view' }, () => h('i', 'none')),
        ]),
      session,
    );
    expect(el.textContent).toBe('edit');
  });

  it('requires both conditions when both are given', async () => {
    const { session } = await signedIn(['iam.grant.everyone']);
    const el = mount(
      () =>
        h('div', [
          h(Can, { perm: 'iam.grant.everyone', actions: ['grant'], action: 'grant' }, () => 'a'),
          h(Can, { perm: 'iam.grant.everyone', actions: ['view'], action: 'grant' }, () => 'b'),
          h(Can, { perm: 'other', actions: ['grant'], action: 'grant' }, () => 'c'),
        ]),
      session,
    );
    expect(el.textContent).toBe('a');
  });

  it('renders nothing when no condition is given', async () => {
    const { session } = await signedIn(['iam.user.read'], true);
    const el = mount(() => h(Can, null, () => 'x'), session);
    expect(el.textContent).toBe('');
  });

  it('reacts to session changes', async () => {
    const { session, state } = await signedIn([]);
    const el = mount(() => h(Can, { perm: 'audit.log.read' }, () => 'audit'), session);
    expect(el.textContent).toBe('');

    state.current = makeMe({ permissions: ['audit.log.read'] });
    await session.refresh(0);
    await nextTick();
    expect(el.textContent).toBe('audit');

    session.reset();
    await nextTick();
    expect(el.textContent).toBe('');
  });

  it('reacts to prop changes', async () => {
    const { session } = await signedIn(['a']);
    const perm = ref('b');
    const el = mount(() => h(Can, { perm: perm.value }, () => 'ok'), session);
    expect(el.textContent).toBe('');

    perm.value = 'a';
    await nextTick();
    expect(el.textContent).toBe('ok');
  });
});

describe('useCan', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
  });

  afterEach(() => {
    apps = [];
  });

  it('exposes has / can / allows for scripts', async () => {
    const { session, state } = await signedIn(['iam.user.update']);
    const api = appWith(session).runWithContext(() => useCan());
    const canEdit = computed(() => api.has('iam.user.update'));

    expect(canEdit.value).toBe(true);
    expect(api.has('iam.user.delete')).toBe(false);
    expect(api.can(['edit'], 'edit')).toBe(true);
    expect(api.can(undefined, 'edit')).toBe(false);
    expect(api.allows({ perm: 'iam.user.update', actions: ['view'], action: 'view' })).toBe(true);
    expect(api.allows({})).toBe(false);

    state.current = makeMe({ permissions: [] });
    await session.refresh(0);
    expect(canEdit.value).toBe(false);
  });

  it('throws a helpful error without the plugin', () => {
    const app = createApp(() => null);
    expect(() => app.runWithContext(() => useCan())).toThrow('createAuthPlugin');
  });
});
