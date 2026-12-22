import { describe, expect, it } from 'vitest';
import { bucketLabel, bucketTitle, formatCost, formatFailureRate } from './usageFormat';
import {
  buildUsageFilters,
  defaultFilterValues,
  granularityOf,
  isFutureDay,
  lastDays,
  withDimension,
} from './usageQuery';

const NOW = new Date(2026, 11, 22, 15, 30);

describe('usage filters', () => {
  it('covers whole days from the start date to the end date', () => {
    const values = defaultFilterValues(NOW);
    expect(values.range).toEqual([new Date(2026, 11, 16), new Date(2026, 11, 22)]);
    expect(buildUsageFilters(values)).toEqual({
      since: new Date(2026, 11, 16).toISOString(),
      until: new Date(2026, 11, 23).toISOString(),
    });
    expect(lastDays(1, NOW)).toEqual([new Date(2026, 11, 22), new Date(2026, 11, 22)]);
  });

  it('maps each dimension to its query parameter and drops cleared ones', () => {
    let values = defaultFilterValues(NOW);
    values = withDimension(values, 'route', '@chat', '@chat');
    values = withDimension(values, 'kb', 'kb_1', '产品手册');
    values = withDimension(values, 'user', 'u-1', 'u-1');
    values = withDimension(values, 'credential', 'cred_1', 'primary');
    values = withDimension(values, 'purpose', 'none', '未标注');
    values = { ...values, status: 'error' };
    expect(buildUsageFilters(values)).toMatchObject({
      requested_target: '@chat',
      kb_id: 'kb_1',
      user_id: 'u-1',
      credential_id: 'cred_1',
      purpose: 'none',
      status: 'error',
    });
    expect(values.dimLabels.kb).toBe('产品手册');

    values = withDimension(values, 'kb', undefined);
    expect(buildUsageFilters(values)).not.toHaveProperty('kb_id');
    expect(values.dimLabels.kb).toBeUndefined();
  });

  it('goes hourly for a single day and blocks days after today', () => {
    expect(granularityOf(lastDays(1, NOW))).toBe('hour');
    expect(granularityOf(lastDays(2, NOW))).toBe('day');
    expect(isFutureDay(new Date(2026, 11, 22, 23, 59), NOW)).toBe(false);
    expect(isFutureDay(new Date(2026, 11, 23), NOW)).toBe(true);
  });
});

describe('usage format', () => {
  it('labels trend buckets by day or by hour', () => {
    const start = new Date(2026, 11, 20, 14).toISOString();
    expect(bucketLabel(start, 'day')).toBe('12-20');
    expect(bucketLabel(start, 'hour')).toBe('14:00');
    expect(bucketTitle(start, 'day')).toBe('2026-12-20');
    expect(bucketTitle(start, 'hour')).toBe('2026-12-20 14:00');
  });

  it('keeps small costs readable and leaves empty rates blank', () => {
    expect(formatCost(0.00031)).toBe('0.0003');
    expect(formatCost(1234.5)).toBe('1,234.50');
    expect(formatCost(undefined)).toBe('—');
    expect(formatFailureRate(0, 0)).toBe('—');
    expect(formatFailureRate(1, 8)).toBe('12.5%');
  });
});
