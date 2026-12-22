import { afterEach, describe, expect, it } from 'vitest';
import { createMemoryHistory, createRouter } from 'vue-router';
import { flush, mount, unmountAll } from '@/testing';
import AdminLayout from './AdminLayout.vue';

const Page = { render: () => null };

describe('AdminLayout', () => {
  afterEach(() => {
    unmountAll();
  });

  it('gives full-height pages the whole content area', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/plain', component: Page },
        { path: '/full', component: Page, meta: { fullHeight: true } },
      ],
    });
    await router.push('/plain');
    const { root } = mount(AdminLayout, {}, {}, { router });
    await flush();
    const main = () => root.querySelector('.admin-layout__main');
    expect(main()?.classList.contains('is-full-height')).toBe(false);

    await router.push('/full');
    await flush();
    expect(main()?.classList.contains('is-full-height')).toBe(true);
  });
});
