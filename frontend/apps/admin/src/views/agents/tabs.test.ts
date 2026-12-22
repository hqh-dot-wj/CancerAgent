import { afterEach, describe, expect, it } from 'vitest';
import { defineComponent, h, ref } from 'vue';
import { createMemoryHistory, createRouter, type Router } from 'vue-router';
import type { AgentOut } from '@/api/agents';
import { ROUTE_NAMES } from '@/router/routes';
import { flush, mount, unmountAll } from '@/testing';
import {
  type AgentTab,
  agentAllows,
  provideActiveTab,
  resolveTab,
  useTabActive,
  useTabQuery,
  visibleTabs,
} from './tabs';

const OWNER = ['view', 'use', 'edit', 'publish', 'grant', 'api_key', 'logs', 'transfer', 'delete'];

function agent(actions: string[]): Pick<AgentOut, 'my_actions'> {
  return { my_actions: actions };
}

/** 版本页签里的子组件（函数式组件里也能 inject）：是否正显示写在 data-shown */
const VersionsProbe = () => h('i', { 'data-shown': String(useTabActive('versions').value) });

/** 详情页的替身：当前页签写在 data-active，按钮切到版本页签 */
const Harness = defineComponent({
  props: { tabs: { type: Array as () => AgentTab[], required: true } },
  setup(props) {
    const active = useTabQuery(ref(props.tabs));
    provideActiveTab(active);
    return () =>
      h('div', [
        h('b', { 'data-active': active.value ?? '' }),
        h('button', { onClick: () => (active.value = 'versions') }, 'versions'),
        h(VersionsProbe),
      ]);
  },
});

async function open(path: string, tabs: AgentTab[]) {
  const Blank = { render: () => null };
  const router: Router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/agents', name: ROUTE_NAMES.agentList, component: Blank },
      { path: '/agents/:agentId', name: ROUTE_NAMES.agentDetail, component: Blank },
    ],
  });
  await router.push(path);
  const mounted = mount(Harness, { tabs }, {}, { router });
  await flush();
  const read = () => ({
    active: mounted.root.querySelector<HTMLElement>('[data-active]')?.dataset.active,
    shown: mounted.root.querySelector<HTMLElement>('[data-shown]')?.dataset.shown,
    query: router.currentRoute.value.query.tab,
  });
  return { ...mounted, router, read };
}

describe('agent detail tabs', () => {
  afterEach(() => {
    unmountAll();
  });

  it('shows every tab to the owner, in a fixed order', () => {
    expect(visibleTabs(agent(OWNER))).toEqual(['build', 'versions', 'grants', 'settings']);
  });

  it('gives users build and versions, editors also settings', () => {
    expect(visibleTabs(agent(['view', 'use']))).toEqual(['build', 'versions']);
    expect(visibleTabs(agent(['view', 'use', 'edit']))).toEqual(['build', 'versions', 'settings']);
  });

  it('leaves only the access tab to manage_any admins, who cannot read the agent', () => {
    expect(visibleTabs(agent(['grant', 'transfer', 'delete']))).toEqual(['grants']);
  });

  it('falls back to build, then to the first visible tab', () => {
    const viewer = visibleTabs(agent(['view']));
    expect(resolveTab('versions', viewer)).toBe('versions');
    expect(resolveTab('settings', viewer)).toBe('build');
    expect(resolveTab(['versions'], viewer)).toBe('build');
    expect(resolveTab(undefined, viewer)).toBe('build');
    expect(resolveTab('build', ['grants'])).toBe('grants');
    expect(resolveTab('build', [])).toBeUndefined();
  });

  it('allows an action only when it is in my_actions', () => {
    expect(agentAllows(agent(OWNER), 'publish')).toBe(true);
    expect(agentAllows(agent(['view', 'use']), 'edit')).toBe(false);
    expect(agentAllows(null, 'view')).toBe(false);
    expect(agentAllows(undefined, 'view')).toBe(false);
  });

  it('opens the tab named by ?tab= and writes the tab back when switched', async () => {
    const { root, read } = await open('/agents/a1?tab=settings', ['build', 'versions', 'settings']);
    expect(read()).toEqual({ active: 'settings', shown: 'false', query: 'settings' });

    root.querySelector('button')?.click();
    await flush();
    expect(read()).toEqual({ active: 'versions', shown: 'true', query: 'versions' });
  });

  it('replaces a ?tab= the user cannot see with the one shown', async () => {
    const { read } = await open('/agents/a1?tab=settings', ['build', 'versions']);
    expect(read()).toEqual({ active: 'build', shown: 'false', query: 'build' });
  });

  it('leaves the address alone without ?tab=, and off the detail route', async () => {
    const { root, router, read } = await open('/agents/a1', ['build', 'versions']);
    expect(read()).toEqual({ active: 'build', shown: 'false', query: undefined });

    await router.push('/agents?tab=x');
    root.querySelector('button')?.click();
    await flush();
    expect(router.currentRoute.value.fullPath).toBe('/agents?tab=x');
  });
});
