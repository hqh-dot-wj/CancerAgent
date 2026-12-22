import { describe, expect, it } from 'vitest';
import {
  arrayOf,
  elementOf,
  operatorApplies,
  operatorsFor,
  rightType,
  takesRight,
} from './conditions';

// 整张表和后端的对照在 fixtures.test.ts（共用样例 operators.json）

describe('condition operators', () => {
  it('pairs element and array types', () => {
    expect(arrayOf('string')).toBe('array[string]');
    expect(arrayOf('array[string]')).toBeNull();
    expect(elementOf('array[number]')).toBe('number');
    expect(elementOf('number')).toBeNull();
  });

  it('knows which operators take a right side', () => {
    expect(takesRight('eq')).toBe(true);
    expect(takesRight('empty')).toBe(false);
    expect(takesRight('is_true')).toBe(false);
  });

  it('types the right side by the operator and the left type', () => {
    expect(rightType('eq', 'string')).toBe('string');
    expect(rightType('in', 'string')).toBe('array[string]');
    expect(rightType('contains', 'array[number]')).toBe('number');
    expect(rightType('contains', 'string')).toBe('string');
    expect(rightType('not_empty', 'object')).toBeNull();
    // 不适用于左边的类型：没有右边
    expect(operatorApplies('gt', 'string')).toBe(false);
    expect(rightType('gt', 'string')).toBeNull();
  });

  it('offers only emptiness checks for objects and files', () => {
    for (const left of ['object', 'file', 'array[object]', 'array[file]'] as const) {
      expect(operatorsFor(left)).toEqual(['empty', 'not_empty']);
    }
  });
});
