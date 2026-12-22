import { describe, expect, it } from 'vitest';
import { reference } from './fixtures';
import { changedFields, hasChanges, sameValue } from './patch';
import { referenceCounts, sortedReferences } from './useReferenceText';

describe('changedFields', () => {
  it('keeps only the fields whose value changed', () => {
    const before = { name: 'a', weight: 100, proxy_url: null as string | null };
    const after = { name: 'a', weight: 200, proxy_url: null as string | null };
    expect(changedFields(before, after)).toEqual({ weight: 200 });
  });

  it('sends null to clear a field and leaves out fields that cannot be sent', () => {
    const before = { proxy_url: 'http://p' as string | null, name: 'a' as string | undefined };
    const after = { proxy_url: null as string | null, name: undefined as string | undefined };
    const changes = changedFields(before, after);
    expect(changes).toEqual({ proxy_url: null });
    expect('name' in changes).toBe(false);
  });

  it('compares objects by value, ignoring key order', () => {
    const before = { rate_limits: { rpm: 1, burst: 2 }, ids: ['a', 'b'] };
    expect(changedFields(before, { rate_limits: { burst: 2, rpm: 1 }, ids: ['a', 'b'] })).toEqual(
      {},
    );
    expect(changedFields(before, { rate_limits: { rpm: 1, burst: 2 }, ids: ['b', 'a'] })).toEqual({
      ids: ['b', 'a'],
    });
    expect(sameValue({ a: { b: 1, c: 2 } }, { a: { c: 2, b: 1 } })).toBe(true);
    expect(hasChanges({})).toBe(false);
  });
});

describe('reference counts', () => {
  it('counts each referrer once and orders knowledge bases first', () => {
    const items = [
      reference('route', 'r1'),
      reference('knowledge_base', 'kb1', { field: 'ocr_model_or_route' }),
      reference('knowledge_base', 'kb1', { field: 'figure_model_or_route' }),
      reference('knowledge_base', 'kb2'),
    ];
    expect(referenceCounts(items)).toEqual([
      ['knowledge_base', 2],
      ['route', 1],
    ]);
    expect(sortedReferences(items).map((item) => item.kind)).toEqual([
      'knowledge_base',
      'knowledge_base',
      'knowledge_base',
      'route',
    ]);
  });
});
