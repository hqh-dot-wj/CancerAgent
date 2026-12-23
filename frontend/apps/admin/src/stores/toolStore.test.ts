import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getStoreStatus, requestStoreSync, type StoreStatusOut } from '@/api/store';
import { toolProblem } from '@/views/tools/fixtures';
import { storeStatus } from '@/views/tools/package/packageFixtures';
import { useToolStore } from './toolStore';

vi.mock('@/api/store', async (original) => ({
  ...(await original<typeof import('@/api/store')>()),
  getStoreStatus: vi.fn(),
  requestStoreSync: vi.fn(),
}));

describe('useToolStore', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.mocked(getStoreStatus).mockReset();
    vi.mocked(requestStoreSync).mockReset();
  });

  it('asks once, however many callers want to know', async () => {
    vi.mocked(getStoreStatus).mockResolvedValue(storeStatus());
    const store = useToolStore();
    expect(store.enabled).toBe(false);
    await Promise.all([store.ensure(), store.ensure()]);
    await store.ensure();
    expect(getStoreStatus).toHaveBeenCalledTimes(1);
    expect(store.enabled).toBe(true);
    expect(store.status?.health).toBe('ok');
  });

  it('remembers that the platform has no store', async () => {
    vi.mocked(getStoreStatus).mockRejectedValue(toolProblem('STORE_NOT_ENABLED', 404));
    const store = useToolStore();
    await store.ensure();
    await store.ensure();
    expect(getStoreStatus).toHaveBeenCalledTimes(1);
    expect([store.enabled, store.disabled, store.error]).toEqual([false, true, undefined]);
  });

  it('treats other failures as unknown and asks again next time', async () => {
    const failure = toolProblem('INTERNAL_ERROR', 500);
    vi.mocked(getStoreStatus).mockRejectedValueOnce(failure).mockResolvedValue(storeStatus());
    const store = useToolStore();
    await store.ensure();
    expect([store.enabled, store.disabled, store.error]).toEqual([false, false, failure]);
    await store.ensure();
    expect([store.enabled, store.error]).toEqual([true, undefined]);
  });

  it('keeps the newest answer when an older one comes back late', async () => {
    let answer: (status: StoreStatusOut) => void = () => undefined;
    vi.mocked(getStoreStatus).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    vi.mocked(requestStoreSync).mockResolvedValue(storeStatus({ syncing: true }));
    const store = useToolStore();
    const slow = store.refresh();
    await store.sync();
    answer(storeStatus({ syncing: false }));
    await slow;
    expect(store.status?.syncing).toBe(true);
  });

  it('lets the page handle a sync that could not be requested', async () => {
    vi.mocked(requestStoreSync).mockRejectedValue(toolProblem('FORBIDDEN', 403));
    await expect(useToolStore().sync()).rejects.toThrow();
  });
});
