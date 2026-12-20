import { describe, expect, it } from 'vitest';
import { safeRedirect } from './redirect';

describe('safeRedirect', () => {
  it.each(['/', '/iam/users', '/iam/users?q=alice&status=active#top', '/audit?since=2026-12-01'])(
    'accepts in-site path %s',
    (target) => {
      expect(safeRedirect(target, '/home')).toBe(target);
    },
  );

  it.each([
    ['protocol-relative', '//evil.com'],
    ['protocol-relative with path', '//evil.com/iam'],
    ['backslash host', '/\\evil.com'],
    ['mixed slashes', '/\\/evil.com'],
    ['backslash in path', '/iam\\users'],
    ['absolute https', 'https://evil.com'],
    ['javascript scheme', 'javascript:alert(1)'],
    ['data scheme', 'data:text/html,hi'],
    ['relative without slash', 'iam/users'],
    ['leading space', ' /iam'],
    ['tab trick', '/\t/evil.com'],
    ['newline trick', '/\n/evil.com'],
    ['carriage return', '/iam\r'],
    ['null byte', '/\u0000/evil.com'],
    ['DEL', '/\u007f'],
    ['empty', ''],
  ])('rejects %s', (_label, target) => {
    expect(safeRedirect(target, '/home')).toBe('/home');
  });

  it('rejects non-string values', () => {
    expect(safeRedirect(undefined, '/home')).toBe('/home');
    expect(safeRedirect(null, '/home')).toBe('/home');
    expect(safeRedirect(['/iam'], '/home')).toBe('/home');
    expect(safeRedirect(42, '/home')).toBe('/home');
  });

  it('keeps percent-encoded slashes inside the site', () => {
    expect(safeRedirect('/%2F%2Fevil.com', '/home')).toBe('/%2F%2Fevil.com');
  });
});
