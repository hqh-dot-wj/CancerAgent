import { beforeEach, describe, expect, it, vi } from 'vitest';
import { nextTick, ref } from 'vue';
import { resolveUserNames, USER_NAMES_BATCH_MAX, type UserNameOut } from '@/api/directory';
import { requestUserNames, resetUserNames, useUserNames, userNameOf } from './useUserNames';

vi.mock('@/api/directory', () => ({
  USER_NAMES_BATCH_MAX: 100,
  resolveUserNames: vi.fn(),
}));

function user(id: string, name: string): UserNameOut {
  return { id, display_name: name, username: id, status: 'active' };
}

const ALICE = user('u1', '爱丽丝');
const BOB = user('u2', '鲍勃');

describe('useUserNames', () => {
  beforeEach(() => {
    resetUserNames();
    vi.mocked(resolveUserNames).mockReset().mockResolvedValue([ALICE, BOB]);
  });

  it('merges ids requested in the same tick into one deduplicated call', async () => {
    requestUserNames(['u1', 'u2', 'u1', null]);
    requestUserNames(['u2', undefined, '']);
    await vi.waitFor(() => expect(userNameOf('u1')).toBe('爱丽丝'));
    expect(resolveUserNames).toHaveBeenCalledTimes(1);
    expect(resolveUserNames).toHaveBeenCalledWith(['u1', 'u2']);
    expect(userNameOf('u2')).toBe('鲍勃');
  });

  it('falls back to the id and never refetches an unknown user', async () => {
    requestUserNames(['u1', 'gone']);
    await vi.waitFor(() => expect(userNameOf('u1')).toBe('爱丽丝'));
    expect(userNameOf('gone')).toBe('gone');
    requestUserNames(['gone', 'u1']);
    await Promise.resolve();
    expect(resolveUserNames).toHaveBeenCalledTimes(1);
    expect(userNameOf(null)).toBe('');
  });

  it('retries ids after a failed request', async () => {
    vi.mocked(resolveUserNames).mockRejectedValueOnce(new Error('offline'));
    requestUserNames(['u1']);
    await vi.waitFor(() => expect(resolveUserNames).toHaveBeenCalledTimes(1));
    await Promise.resolve();
    expect(userNameOf('u1')).toBe('u1');
    requestUserNames(['u1']);
    await vi.waitFor(() => expect(userNameOf('u1')).toBe('爱丽丝'));
    expect(resolveUserNames).toHaveBeenCalledTimes(2);
  });

  it('splits large requests into batches of the backend limit', async () => {
    vi.mocked(resolveUserNames).mockResolvedValue([]);
    const ids = Array.from({ length: USER_NAMES_BATCH_MAX + 1 }, (_, index) => `u${index}`);
    requestUserNames(ids);
    await vi.waitFor(() => expect(resolveUserNames).toHaveBeenCalledTimes(2));
    expect(vi.mocked(resolveUserNames).mock.calls.map(([batch]) => batch.length)).toEqual([
      USER_NAMES_BATCH_MAX,
      1,
    ]);
  });

  it('requests again when the watched ids change', async () => {
    const ids = ref<string[]>(['u1']);
    const { nameOf } = useUserNames(ids);
    await vi.waitFor(() => expect(nameOf('u1')).toBe('爱丽丝'));
    ids.value = ['u1', 'u2'];
    await nextTick();
    await vi.waitFor(() => expect(nameOf('u2')).toBe('鲍勃'));
    expect(resolveUserNames).toHaveBeenLastCalledWith(['u2']);
  });
});
