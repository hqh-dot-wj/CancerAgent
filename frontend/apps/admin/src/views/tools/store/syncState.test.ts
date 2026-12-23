import { describe, expect, it } from 'vitest';
import { storeStatus } from '../package/packageFixtures';
import { externalUrl, storePackageRoute } from './storeRoute';
import { syncFinished, syncTimeText, type SyncWait } from './syncState';

const BEFORE = '2026-12-20T06:00:00Z';
const wait = (extra: Partial<SyncWait> = {}): SyncWait => ({
  before: BEFORE,
  seen: false,
  polls: 0,
  ...extra,
});

describe('syncTimeText', () => {
  it('drops the date for today only', () => {
    const morning = new Date(2026, 11, 20, 10, 20, 5);
    expect(syncTimeText(morning.toISOString(), new Date(2026, 11, 20, 23, 0))).toBe('10:20');
    expect(syncTimeText(morning.toISOString(), new Date(2026, 11, 21, 0, 1))).toBe(
      '2026-12-20 10:20:05',
    );
    expect(syncTimeText(null)).toBe('—');
  });
});

describe('syncFinished', () => {
  it('waits for a requested run to begin before it can be over', () => {
    const idle = storeStatus({ last_attempt_at: BEFORE });
    expect(syncFinished(idle, wait())).toBe(false);
    expect(syncFinished(idle, wait({ seen: true }))).toBe(true);
    expect(syncFinished(storeStatus({ last_attempt_at: BEFORE, syncing: true }), wait())).toBe(
      false,
    );
    expect(syncFinished(storeStatus({ last_attempt_at: '2026-12-20T07:00:00Z' }), wait())).toBe(
      true,
    );
    expect(syncFinished(null, wait({ seen: true }))).toBe(false);
  });
});

describe('store addresses', () => {
  it('only treats http and https as links', () => {
    expect(externalUrl('https://store.example.test/a')).toBe('https://store.example.test/a');
    for (const value of ['javascript:alert(1)', 'data:text/html,x', '/relative', '', null]) {
      expect(externalUrl(value)).toBe('');
    }
  });

  it('splits the package id over the two route parameters', () => {
    expect(storePackageRoute('com.example/orders')).toEqual({
      name: 'ToolStorePackage',
      params: { namespace: 'com.example', name: 'orders' },
    });
  });
});
