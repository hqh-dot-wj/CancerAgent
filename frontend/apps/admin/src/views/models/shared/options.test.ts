import { describe, expect, it } from 'vitest';
import { AUTH_TYPES, credentialStatusAt, ROUTE_CATEGORIES } from './options';

const NOW = Date.parse('2026-12-21T08:00:00Z');

describe('options', () => {
  it('shows a credential as enabled once its cooldown has passed', () => {
    expect(credentialStatusAt('cooldown', '2026-12-21T07:59:59Z', NOW)).toBe('enabled');
    expect(credentialStatusAt('exhausted', '2026-12-21T08:00:00Z', NOW)).toBe('enabled');
    expect(credentialStatusAt('cooldown', '2026-12-21T08:00:01Z', NOW)).toBe('cooldown');
    expect(credentialStatusAt('cooldown', null, NOW)).toBe('cooldown');
    expect(credentialStatusAt('cooldown', 'not a time', NOW)).toBe('cooldown');
  });

  it('leaves the other statuses alone', () => {
    expect(credentialStatusAt('invalid', '2026-12-20T00:00:00Z', NOW)).toBe('invalid');
    expect(credentialStatusAt('disabled', '2026-12-20T00:00:00Z', NOW)).toBe('disabled');
    expect(credentialStatusAt('enabled', undefined, NOW)).toBe('enabled');
  });

  it('offers neither mtls for providers nor embedding for routes', () => {
    expect(AUTH_TYPES).not.toContain('mtls');
    expect(AUTH_TYPES).toContain('custom_headers');
    expect(ROUTE_CATEGORIES).not.toContain('embedding');
    expect(ROUTE_CATEGORIES).toContain('ocr_doc');
  });
});
