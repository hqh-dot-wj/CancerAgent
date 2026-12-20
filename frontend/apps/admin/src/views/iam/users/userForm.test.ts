import { describe, expect, it } from 'vitest';
import { deviceLabel } from './device';
import {
  createPayload,
  emailInvalid,
  emptyFilters,
  maskUsername,
  profilePatch,
  sameIds,
  userListQuery,
  usernameTooShort,
} from './userForm';

describe('username input', () => {
  it('lowercases and drops characters the backend would reject', () => {
    expect(maskUsername('Alice.Wang')).toBe('alice.wang');
    expect(maskUsername(' 张三 bob_01 ')).toBe('bob_01');
    expect(maskUsername('-_.x-y')).toBe('x-y');
    expect(maskUsername('a'.repeat(80))).toHaveLength(64);
  });

  it('only has the minimum length left to check', () => {
    expect(usernameTooShort('ab')).toBe(true);
    expect(usernameTooShort('abc')).toBe(false);
  });
});

describe('emailInvalid', () => {
  it('treats blank as not filled and checks the rest like the backend', () => {
    expect(emailInvalid('')).toBe(false);
    expect(emailInvalid('   ')).toBe(false);
    expect(emailInvalid(' a@b.cn ')).toBe(false);
    expect(emailInvalid('a@b')).toBe(true);
    expect(emailInvalid('a b@c.cn')).toBe(true);
  });
});

describe('createPayload', () => {
  it('trims the name and sends a blank email as null', () => {
    expect(
      createPayload({ username: 'bob', displayName: ' 鲍勃 ', email: ' ', groupIds: ['g1'] }),
    ).toEqual({ username: 'bob', display_name: '鲍勃', email: null, group_ids: ['g1'] });
  });
});

describe('profilePatch', () => {
  const current = { display_name: '鲍勃', email: 'bob@a.cn' };

  it('only sends the fields that changed', () => {
    expect(profilePatch(current, { displayName: ' 鲍勃 ', email: 'bob@a.cn' })).toEqual({});
    expect(profilePatch(current, { displayName: '鲍勃二', email: 'bob@a.cn' })).toEqual({
      display_name: '鲍勃二',
    });
  });

  it('clears the email with null', () => {
    expect(profilePatch(current, { displayName: '鲍勃', email: '' })).toEqual({ email: null });
    expect(
      profilePatch({ display_name: 'x', email: null }, { displayName: 'x', email: '' }),
    ).toEqual({});
  });
});

describe('sameIds', () => {
  it('ignores order', () => {
    expect(sameIds(['a', 'b'], ['b', 'a'])).toBe(true);
    expect(sameIds(['a'], ['a', 'b'])).toBe(false);
    expect(sameIds([], [])).toBe(true);
  });
});

describe('userListQuery', () => {
  it('drops empty filters and takes the single selected department', () => {
    expect(userListQuery(emptyFilters())).toEqual({
      q: undefined,
      status: undefined,
      group_id: undefined,
      role_id: undefined,
    });
    expect(
      userListQuery({ q: ' 鲍 ', status: 'disabled', groupIds: ['g1'], roleId: 'role_admin' }),
    ).toEqual({ q: '鲍', status: 'disabled', group_id: 'g1', role_id: 'role_admin' });
  });
});

describe('deviceLabel', () => {
  it('names the browser and the system', () => {
    const chrome =
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
    const edge = `${chrome} Edg/131.0.0.0`;
    const iphone =
      'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1';
    const android =
      'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36';
    const firefox = 'Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0';

    expect(deviceLabel(chrome)).toBe('Chrome · Windows');
    expect(deviceLabel(edge)).toBe('Edge · Windows');
    expect(deviceLabel(iphone)).toBe('Safari · iOS');
    expect(deviceLabel(android)).toBe('Chrome · Android');
    expect(deviceLabel(firefox)).toBe('Firefox · Linux');
  });

  it('falls back to the raw value or the empty placeholder', () => {
    expect(deviceLabel('python-httpx/0.28')).toBe('python-httpx/0.28');
    expect(deviceLabel(null)).toBe('—');
    expect(deviceLabel('')).toBe('—');
  });
});
