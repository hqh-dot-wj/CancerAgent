import { describe, expect, it } from 'vitest';
import { API_PREFIX, APP_NAME } from './index';

describe('@agent-platform/shared', () => {
  it('exposes agreed API prefixes from architecture.md', () => {
    expect(APP_NAME).toBe('企业智能体平台');
    expect(API_PREFIX.admin).toBe('/api/admin/v1');
    expect(API_PREFIX.portal).toBe('/api/portal/v1');
    expect(API_PREFIX.open).toBe('/api/open/v1');
    expect(API_PREFIX.store).toBe('/store/api/v1');
  });
});
