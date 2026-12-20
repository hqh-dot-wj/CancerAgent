import { describe, expect, it } from 'vitest';
import { EMPTY_VALUE, formatDate, formatDateTime } from './format';

// 用本地时间构造，断言不依赖运行测试的机器所在时区
const local = new Date(2026, 0, 5, 9, 3, 7);

describe('formatDateTime', () => {
  it('shows a UTC ISO string in local time to the second', () => {
    expect(formatDateTime(local.toISOString())).toBe('2026-01-05 09:03:07');
    expect(formatDateTime(local)).toBe('2026-01-05 09:03:07');
  });

  it('shows the placeholder for missing values', () => {
    expect(formatDateTime(null)).toBe(EMPTY_VALUE);
    expect(formatDateTime(undefined)).toBe(EMPTY_VALUE);
    expect(formatDateTime('')).toBe(EMPTY_VALUE);
  });

  it('returns unparseable input unchanged', () => {
    expect(formatDateTime('not a date')).toBe('not a date');
  });
});

describe('formatDate', () => {
  it('keeps only the date part', () => {
    expect(formatDate(local.toISOString())).toBe('2026-01-05');
    expect(formatDate(null)).toBe(EMPTY_VALUE);
    expect(formatDate('not a date')).toBe('not a date');
  });
});
