import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { listUserSessions, revokeUserSession, type SessionOut, type UserOut } from '@/api/users';
import { flush, mount, probeTableColumns, unmountAll } from '@/testing';
import UserSessionsTab from './UserSessionsTab.vue';

vi.mock('@/api/users', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/users')>()),
  listUserSessions: vi.fn(),
  revokeUserSession: vi.fn(),
  revokeUserSessions: vi.fn(),
}));

const REVOKER = { permissions: ['iam.user.read', 'iam.session.read', 'iam.session.revoke'] };
const alice: UserOut = {
  id: 'u-alice',
  username: 'alice',
  display_name: '爱丽丝',
  email: null,
  status: 'active',
  locked: false,
  must_change_password: false,
  is_super_admin: false,
  last_login_at: null,
  created_at: '2026-12-01T00:00:00Z',
  groups: [],
  roles: [],
};

function session(n: number): SessionOut {
  return {
    session_id: `s${n}`,
    current: false,
    ip: `10.0.0.${n}`,
    user_agent: null,
    created_at: '2026-12-20T08:00:00Z',
    last_seen_at: '2026-12-20T09:00:00Z',
  };
}

function deferred<T>() {
  let resolve: (value: T) => void = () => {};
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

function ips(): string[] {
  return [...document.querySelectorAll('.el-table__body tr')].map(
    (row) => row.querySelectorAll('td')[2]?.textContent?.trim() ?? '',
  );
}

function revokeButtons(): HTMLButtonElement[] {
  return [...document.querySelectorAll<HTMLButtonElement>('.el-table__body button')];
}

describe('UserSessionsTab', () => {
  beforeEach(() => {
    vi.mocked(listUserSessions).mockReset();
    vi.mocked(listUserSessions).mockResolvedValue([session(1), session(2), session(3)]);
    vi.mocked(revokeUserSession).mockReset();
    vi.mocked(revokeUserSession).mockResolvedValue();
  });

  afterEach(unmountAll);

  it('renders every column for a row without fields', async () => {
    mount(UserSessionsTab, { user: alice, isSelf: false }, REVOKER);
    await flush();

    expect(ips()).toEqual(['10.0.0.1', '10.0.0.2', '10.0.0.3']);
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('keeps the newest list when reloads overlap', async () => {
    mount(UserSessionsTab, { user: alice, isSelf: false }, REVOKER);
    await flush();
    const older = deferred<SessionOut[]>();
    const newer = deferred<SessionOut[]>();
    vi.mocked(listUserSessions)
      .mockReturnValueOnce(older.promise)
      .mockReturnValueOnce(newer.promise);

    revokeButtons()[0]?.click();
    await flush();
    revokeButtons()[1]?.click();
    await flush();
    newer.resolve([session(3)]);
    await flush();
    older.resolve([session(2), session(3)]);
    await flush();

    expect(revokeUserSession).toHaveBeenCalledTimes(2);
    expect(ips()).toEqual(['10.0.0.3']);
  });
});
