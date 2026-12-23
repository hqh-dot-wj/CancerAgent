import { describe, expect, it } from 'vitest';
import { formatBytes, formatTime, shortHash } from './format';

describe('format', () => {
  it('大小按 1024 进位，够三位数不带小数', () => {
    expect([0, 1023, 1024, 48_210, 1_048_576, 157_286_400].map(formatBytes)).toEqual([
      '0 B',
      '1023 B',
      '1.0 KB',
      '47.1 KB',
      '1.0 MB',
      '150 MB',
    ]);
    expect(formatBytes(null)).toBe('—');
  });

  it('时间按浏览器的时区显示到分钟，没有值时是占位符', () => {
    const local = new Date(2026, 11, 3, 4, 5, 6);
    expect(formatTime(local.toISOString())).toBe('2026-12-03 04:05');
    expect(formatTime(null)).toBe('—');
    expect(formatTime('不是时间')).toBe('不是时间');
  });

  it('哈希只显示前 12 位', () => {
    expect(shortHash('0123456789abcdef')).toBe('0123456789ab');
  });
});
