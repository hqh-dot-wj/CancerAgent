import { describe, expect, it } from 'vitest';
import { isOfKind, kindRows } from './bindingKinds';
import { binding } from './bindingsTesting';

const ORDERS = binding('b1');
const CLEAN = binding('b2', { tool: { ...binding('b2').tool, type: 'function' } });
const PUBLISH = binding('sk1', { tool: { ...binding('sk1').tool, type: 'skill' } });
const LOADED = [ORDERS, PUBLISH, CLEAN];

function shown(rows: ReturnType<typeof kindRows>): [string, number][] {
  return rows.map((row) => [row.id, row.position]);
}

describe('binding kinds', () => {
  it('counts MCP and function tools as tools, packages with scripts as skills', () => {
    expect(LOADED.map((item) => isOfKind(item, 'tool'))).toEqual([true, false, true]);
    expect(LOADED.map((item) => isOfKind(item, 'skill'))).toEqual([false, true, false]);
  });

  it('lists each kind apart, with positions in its own list', () => {
    expect(shown(kindRows(LOADED, ['b2'], 'tool', true))).toEqual([
      ['b1', -1],
      ['b2', 0],
    ]);
    expect(shown(kindRows(LOADED, ['sk1'], 'skill', true))).toEqual([['sk1', 0]]);
  });

  it('keeps a row for picks of the other kind, repeats and deleted ones', () => {
    expect(shown(kindRows(LOADED, ['sk1', 'b1', 'b1', 'gone'], 'tool', true))).toEqual([
      ['b1', 1],
      ['sk1', 0],
      ['b2', -1],
      ['b1', 2],
      ['gone', 3],
    ]);
  });
});
