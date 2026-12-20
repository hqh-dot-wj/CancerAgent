import { describe, expect, it } from 'vitest';
import { toCursorPage } from './page';

describe('toCursorPage', () => {
  it('fills missing cursor and total', () => {
    expect(toCursorPage({ items: ['a', 'b'], has_more: false, total_capped: false })).toEqual({
      items: ['a', 'b'],
      next_cursor: null,
      has_more: false,
      total: 2,
      total_capped: false,
    });
  });

  it('keeps values the server sent', () => {
    const page = { items: ['a'], next_cursor: 'c1', has_more: true, total: 9, total_capped: true };
    expect(toCursorPage(page)).toEqual(page);
  });

  it('treats a null total like a missing one', () => {
    expect(
      toCursorPage({ items: [], has_more: false, total: null, total_capped: false }).total,
    ).toBe(0);
  });
});
