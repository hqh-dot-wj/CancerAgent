import { describe, expect, it } from 'vitest';
import { buildQuery } from './query';

describe('buildQuery', () => {
  it('returns an empty string when nothing is set', () => {
    expect(buildQuery({})).toBe('');
    expect(buildQuery({ q: undefined, status: null, group_id: '' })).toBe('');
  });

  it('skips undefined, null and empty strings', () => {
    expect(buildQuery({ q: 'zhang', status: undefined, group_id: '', role_id: null })).toBe(
      '?q=zhang',
    );
  });

  it('keeps false, zero and serializes numbers', () => {
    expect(buildQuery({ include_descendants: false, limit: 20, offset: 0 })).toBe(
      '?include_descendants=false&limit=20&offset=0',
    );
  });

  it('repeats keys for arrays and skips empty items', () => {
    expect(buildQuery({ id: ['a', '', 'b', undefined] })).toBe('?id=a&id=b');
    expect(buildQuery({ id: [] })).toBe('');
  });

  it('encodes special characters', () => {
    expect(buildQuery({ q: '张 三&x=1', cursor: 'a/b+c' })).toBe(
      '?q=%E5%BC%A0+%E4%B8%89%26x%3D1&cursor=a%2Fb%2Bc',
    );
  });
});
