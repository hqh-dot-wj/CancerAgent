import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../docs/api/openapi.json?raw';
import type { ConditionItem, Ref } from '../dsl/types';
import {
  CONDITION_ITEMS_MAX,
  expectedRight,
  hasRight,
  newCondition,
  operatorChoices,
  sameRef,
  toggledLogic,
  withLeft,
  withOp,
} from './conditionRules';

const schemas = (
  JSON.parse(openapiText) as {
    components: { schemas: Record<string, { properties: Record<string, { maxItems?: number }> }> };
  }
).components.schemas;

function ref(namespace: string, name: string): Ref {
  return { ref: [namespace, name] };
}

function item(extra: Partial<ConditionItem>): ConditionItem {
  return { left: null, op: null, right: null, ...extra };
}

describe('condition rules', () => {
  it('caps the rows like the DSL schema and starts a branch with one empty row', () => {
    expect(CONDITION_ITEMS_MAX).toBe(schemas.Condition?.properties.items?.maxItems);
    expect(newCondition()).toEqual({
      logic: 'and',
      items: [{ left: null, op: null, right: null }],
    });
  });

  it('toggles and / or', () => {
    expect(toggledLogic('and')).toBe('or');
    expect(toggledLogic('or')).toBe('and');
    expect(toggledLogic(undefined)).toBe('or');
  });

  it('compares references by both segments', () => {
    expect(sameRef(ref('start', 'query'), ref('start', 'query'))).toBe(true);
    expect(sameRef(ref('start', 'query'), ref('llm', 'query'))).toBe(false);
    expect(sameRef(null, ref('start', 'query'))).toBe(false);
  });

  it('offers the operators of the left type, or only the chosen one when the type is unknown', () => {
    expect(operatorChoices('boolean', null)).toEqual(['is_true', 'is_false', 'empty', 'not_empty']);
    expect(operatorChoices(null, 'gt')).toEqual(['gt']);
    expect(operatorChoices(null, null)).toEqual([]);
  });

  it('knows which operators take a right side and of which type', () => {
    expect(hasRight('eq')).toBe(true);
    expect(hasRight('empty')).toBe(false);
    expect(hasRight(null)).toBe(false);
    expect(expectedRight('in', 'string')).toBe('array[string]');
    expect(expectedRight('contains', 'array[number]')).toBe('number');
    expect(expectedRight('eq', null)).toBeNull();
  });

  describe('picking a new left', () => {
    it('starts with the first operator of its type', () => {
      expect(withLeft(item({}), ref('start', 'amount'), null, 'number')).toEqual({
        left: ref('start', 'amount'),
        op: 'eq',
        right: null,
      });
      expect(withLeft(item({}), ref('start', 'vip'), null, 'boolean').op).toBe('is_true');
    });

    it('keeps an operator that still applies and a right side of the same type', () => {
      const before = item({ left: ref('start', 'query'), op: 'contains', right: { value: 'a' } });
      expect(withLeft(before, ref('conv', 'tags'), 'string', 'array[string]')).toEqual({
        left: ref('conv', 'tags'),
        op: 'contains',
        right: { value: 'a' },
      });
    });

    it('replaces an operator that does not apply and clears a right side of another type', () => {
      const before = item({
        left: ref('start', 'query'),
        op: 'starts_with',
        right: { value: 'a' },
      });
      expect(withLeft(before, ref('start', 'amount'), 'string', 'number')).toEqual({
        left: ref('start', 'amount'),
        op: 'eq',
        right: null,
      });
    });

    it('leaves the rest alone when a type is unknown', () => {
      const broken = item({ left: ref('gone', 'x'), op: 'eq', right: { value: 'a' } });
      expect(withLeft(broken, ref('start', 'query'), null, 'string')).toEqual({
        left: ref('start', 'query'),
        op: 'eq',
        right: { value: 'a' },
      });
      const unknown = withLeft(broken, ref('end', 'x'), 'string', null);
      expect(unknown).toMatchObject({ op: 'eq', right: { value: 'a' } });
    });
  });

  describe('picking a new operator', () => {
    const query = item({ left: ref('start', 'query'), op: 'eq', right: { value: 'a' } });

    it('keeps the right side while its type stays', () => {
      expect(withOp(query, 'ne', 'string').right).toEqual({ value: 'a' });
      expect(withOp(query, 'contains', 'string').right).toEqual({ value: 'a' });
    });

    it('clears the right side when its type changes or it has none', () => {
      expect(withOp(query, 'in', 'string')).toEqual({ ...query, op: 'in', right: null });
      expect(withOp(query, 'empty', 'string')).toEqual({ ...query, op: 'empty', right: null });
      expect(withOp(query, 'not_empty', null).right).toBeNull();
    });
  });
});
