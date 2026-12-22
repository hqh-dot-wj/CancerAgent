import { describe, expect, it } from 'vitest';
import type { FieldDecl } from '../dsl/types';
import {
  cleanOptions,
  defaultFits,
  maskFieldName,
  nameProblems,
  newFieldDecl,
  retypeField,
  uniqueFieldName,
} from './fieldDecl';

function field(name: string, extra: Partial<FieldDecl> = {}): FieldDecl {
  return { ...newFieldDecl(name, 'string'), ...extra };
}

describe('maskFieldName', () => {
  it('keeps names matching ^[a-z][a-z0-9_]{0,63}$', () => {
    expect(maskFieldName('Order_ID')).toBe('order_id');
    expect(maskFieldName('_1st-name 姓名')).toBe('stname');
    expect(maskFieldName('123')).toBe('');
    expect(maskFieldName('a'.repeat(80))).toHaveLength(64);
  });
});

describe('uniqueFieldName', () => {
  it('takes the first free number', () => {
    expect(uniqueFieldName('input', [])).toBe('input_1');
    expect(uniqueFieldName('input', [field('input_1'), field('input_3')])).toBe('input_2');
  });
});

describe('retypeField', () => {
  const text = field('city', {
    options: ['北京', '上海'],
    max_length: 10,
    default: { value: '北京' },
  });

  it('drops string-only settings and a default that no longer fits', () => {
    expect(retypeField(text, 'number')).toMatchObject({
      type: 'number',
      options: [],
      max_length: null,
      default: null,
    });
  });

  it('keeps what still applies', () => {
    expect(retypeField(text, 'string')).toEqual(text);
    const flag = field('ok', { type: 'number', default: { value: 1 } });
    expect(retypeField(flag, 'number').default).toEqual({ value: 1 });
  });
});

describe('defaultFits', () => {
  it('checks the constant against the type', () => {
    expect(defaultFits('a', 'string')).toBe(true);
    expect(defaultFits(1, 'string')).toBe(false);
    expect(defaultFits(['a'], 'array[string]')).toBe(true);
    expect(defaultFits([1], 'array[string]')).toBe(false);
    expect(defaultFits(true, 'boolean')).toBe(true);
    expect(defaultFits({}, 'object')).toBe(false);
  });
});

describe('nameProblems', () => {
  it('marks reserved names and later duplicates, skipping empty names', () => {
    const fields = [field('a'), field('query'), field('a'), field(''), field('')];
    expect([...nameProblems(fields, ['query', 'files'])]).toEqual([
      [1, 'reserved'],
      [2, 'duplicate'],
    ]);
  });
});

describe('cleanOptions', () => {
  it('trims, drops empty and duplicate options', () => {
    expect(cleanOptions([' a ', 'b', 'a', '', '   '])).toEqual(['a', 'b']);
    expect(cleanOptions(['x'.repeat(120)])[0]).toHaveLength(100);
  });
});
