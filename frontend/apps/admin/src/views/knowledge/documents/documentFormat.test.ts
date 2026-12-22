import { describe, expect, it } from 'vitest';
import type { DocumentOut } from '@/api/knowledgeDocuments';
import { i18n } from '@/plugins/i18n';
import {
  downloadable,
  elapsedMs,
  formatDuration,
  formatSize,
  manualEditCount,
  settledBetween,
  shaPrefix,
  statusTone,
} from './documentFormat';

const translator = {
  t: (key: string, named: Record<string, unknown>) => i18n.global.t(key, named),
};

function doc(id: string, status: DocumentOut['status']): DocumentOut {
  return { id, status } as DocumentOut;
}

describe('documentFormat', () => {
  it('formats sizes in KB below 1 MB and in MB above', () => {
    expect(formatSize(0)).toBe('0 KB');
    expect(formatSize(300)).toBe('1 KB');
    expect(formatSize(1024 * 1023)).toBe('1023 KB');
    expect(formatSize(1024 * 1024)).toBe('1.0 MB');
    expect(formatSize(1024 * 1024 * 12.34)).toBe('12.3 MB');
    expect(formatSize(undefined)).toBe('—');
  });

  it('colors statuses and tolerates a missing one', () => {
    expect(statusTone('ready')).toBe('success');
    expect(statusTone('processing')).toBe('primary');
    expect(statusTone('failed')).toBe('danger');
    expect(statusTone('uploading')).toBe('info');
    expect(statusTone('deleting')).toBe('info');
    expect(statusTone(undefined)).toBe('info');
  });

  it('keeps the first 12 characters of the fingerprint', () => {
    expect(shaPrefix('0123456789abcdef')).toBe('0123456789ab');
    expect(shaPrefix(undefined)).toBe('—');
  });

  it('notices documents that reach a final state between two loads', () => {
    const processing = [doc('a', 'processing'), doc('b', 'ready')];
    expect(settledBetween(processing, [doc('a', 'processing'), doc('b', 'ready')])).toBe(false);
    expect(settledBetween(processing, [doc('a', 'ready'), doc('b', 'ready')])).toBe(true);
    expect(settledBetween(processing, [doc('a', 'failed'), doc('b', 'ready')])).toBe(true);
    expect(settledBetween([doc('a', 'uploading')], [doc('a', 'processing')])).toBe(false);
    // 删除中的从本页消失：删完了
    expect(settledBetween([doc('a', 'deleting')], [])).toBe(true);
    // 已就绪的从本页消失（翻页、筛选）不算
    expect(settledBetween([doc('b', 'ready')], [])).toBe(false);
  });

  it('writes durations in seconds, minutes or hours', () => {
    expect(formatDuration(12_345, translator)).toBe('12.3 秒');
    expect(formatDuration(-5, translator)).toBe('0 秒');
    expect(formatDuration(125_000, translator)).toBe('2 分 5 秒');
    expect(formatDuration(3_780_000, translator)).toBe('1 小时 3 分');
    expect(elapsedMs('2026-12-20T08:00:00Z', '2026-12-20T08:00:12.5Z')).toBe(12_500);
    expect(elapsedMs('2026-12-20T08:00:12Z', '2026-12-20T08:00:00Z')).toBeUndefined();
    expect(elapsedMs(null, '2026-12-20T08:00:00Z')).toBeUndefined();
  });

  it('downloads only documents whose file is there, and counts hand edits', () => {
    expect(
      ['uploading', 'processing', 'ready', 'failed', 'deleting'].map((s) =>
        downloadable(s as DocumentOut['status']),
      ),
    ).toEqual([false, true, true, true, false]);
    expect(downloadable(undefined)).toBe(false);
    expect(manualEditCount({ edited_paragraph_count: 2, removed_paragraph_count: 1 })).toBe(3);
    expect(manualEditCount(undefined)).toBe(0);
  });
});
