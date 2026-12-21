import { afterEach, describe, expect, it } from 'vitest';
import type { DocumentOut } from '@/api/knowledgeDocuments';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import {
  type FigureStats,
  figuresText,
  formatSize,
  parseSummary,
  settledBetween,
  shaPrefix,
  statusTone,
  type Translator,
  warningText,
} from './documentFormat';

function doc(id: string, status: DocumentOut['status']): DocumentOut {
  return { id, status } as DocumentOut;
}

const translator: Translator = { t: (key, named) => i18n.global.t(key, named) };

function figures(patch: Partial<FigureStats> = {}): FigureStats {
  return { found: 1, content: 0, filtered: 0, unreadable: [], ...patch };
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

  it('summarizes the parse report and skips missing fields', () => {
    expect(
      parseSummary({
        plugin: 'pdf',
        pages_total: 120,
        pages_local: 112,
        pages_ocr: 8,
        warnings: ['ocr_skipped_pages:3,7', 42],
      }),
    ).toEqual({
      pagesTotal: 120,
      pagesLocal: 112,
      pagesOcr: 8,
      warnings: ['ocr_skipped_pages:3,7'],
    });
    expect(parseSummary({ plugin: 'text', pages_total: null, pages_ocr: 0 })).toEqual({
      pagesTotal: undefined,
      pagesLocal: undefined,
      pagesOcr: 0,
      warnings: [],
    });
    expect(parseSummary({})).toBeUndefined();
    expect(parseSummary({ plugin: 'text', pages_total: null, warnings: [] })).toBeUndefined();
    expect(parseSummary(undefined)).toBeUndefined();
  });

  it('counts figures by where they went', () => {
    const summary = parseSummary({
      figures: {
        found: 14,
        content: 3,
        filtered: { small: 9, repeated: 1 },
        unreadable: { placeholder: 1, linked: 2 },
      },
    });
    expect(summary?.figures).toEqual({
      found: 14,
      content: 3,
      filtered: 10,
      unreadable: [
        { reason: 'placeholder', count: 1 },
        { reason: 'linked', count: 2 },
      ],
    });
  });

  it('ignores figure counts that are not non-negative integers', () => {
    const summary = parseSummary({
      figures: {
        found: 6,
        content: '3',
        filtered: { small: -1, blank: 2, thin: 'x' },
        unreadable: { broken: 1.5, too_large: 0, over_limit: 4 },
      },
    });
    expect(summary?.figures).toEqual({
      found: 6,
      content: 0,
      filtered: 2,
      unreadable: [{ reason: 'over_limit', count: 4 }],
    });
    expect(
      parseSummary({ figures: { found: 2, filtered: [1], unreadable: null } })?.figures,
    ).toEqual({ found: 2, content: 0, filtered: 0, unreadable: [] });
  });

  it('leaves figures out when the format does not count them or none were found', () => {
    expect(parseSummary({ pages_total: 3 })?.figures).toBeUndefined();
    // 一张图都没有、或 found 不可用：图片不算一项，整块解析报告也不显示
    expect(parseSummary({ figures: { found: 0, content: 0 } })).toBeUndefined();
    expect(parseSummary({ figures: { found: -1 } })).toBeUndefined();
    expect(parseSummary({ figures: { found: '14' } })).toBeUndefined();
    expect(parseSummary({ figures: [14] })).toBeUndefined();
    expect(parseSummary({ figures: { found: 1, content: 1 } })).toEqual({
      pagesTotal: undefined,
      pagesLocal: undefined,
      pagesOcr: undefined,
      figures: { found: 1, content: 1, filtered: 0, unreadable: [] },
      warnings: [],
    });
  });
});

describe('figuresText', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it('joins the non-zero parts and spells out only the unreadable reasons', () => {
    const full = figures({
      found: 14,
      content: 3,
      filtered: 10,
      unreadable: [{ reason: 'placeholder', count: 1 }],
    });
    expect(figuresText(full, translator)).toBe(
      '14 处 · 待识别 3 · 已过滤 10 · 未取到 1（占位图 1）',
    );
    expect(figuresText(figures({ found: 5, content: 5 }), translator)).toBe('5 处 · 待识别 5');
    expect(figuresText(figures({ found: 2, filtered: 2 }), translator)).toBe('2 处 · 已过滤 2');
  });

  it('names every unreadable reason and keeps unknown ones as they are', () => {
    const unreadable = [
      { reason: 'placeholder', count: 1 },
      { reason: 'linked', count: 1 },
      { reason: 'unsupported', count: 1 },
      { reason: 'broken', count: 1 },
      { reason: 'too_large', count: 1 },
      { reason: 'over_limit', count: 1 },
      { reason: 'encrypted', count: 2 },
    ];
    expect(figuresText(figures({ found: 8, unreadable }), translator)).toBe(
      '8 处 · 未取到 8（占位图 1、外链图片 1、格式不支持 1、已损坏 1、过大 1、超出上限 1、encrypted 2）',
    );
  });

  it('reads in English', () => {
    setI18nLocale('en');
    const full = figures({
      found: 14,
      content: 3,
      filtered: 10,
      unreadable: [
        { reason: 'placeholder', count: 1 },
        { reason: 'broken', count: 2 },
      ],
    });
    expect(figuresText(full, translator)).toBe(
      '14 images · pending 3 · filtered 10 · unavailable 3 (placeholder 1, broken 2)',
    );
    expect(figuresText(figures(), translator)).toBe('1 image');
  });
});

describe('warningText', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it('translates known warning codes', () => {
    expect(warningText('figures_not_described:3', translator)).toBe('3 处图片未识别');
    expect(warningText('figures_unreadable:1', translator)).toBe('1 处图片未取到');
    expect(warningText('ocr_skipped_pages:3,7', translator)).toBe('第 3、7 页未识别');
    expect(warningText('ocr_skipped_pages:12', translator)).toBe('第 12 页未识别');
    expect(warningText('ocr_rejected:MODEL_NOT_FOUND_OR_DISABLED', translator)).toBe(
      'OCR 不可用：MODEL_NOT_FOUND_OR_DISABLED',
    );
  });

  it('shows unknown or malformed codes as they are', () => {
    for (const code of [
      'pdf_outline_missing',
      'something_new:1',
      'figures_not_described',
      'figures_not_described:x',
      'figures_unreadable:-1',
      'ocr_skipped_pages:',
      'ocr_skipped_pages:3,a',
      'ocr_rejected:',
      'ocr_rejected',
    ]) {
      expect(warningText(code, translator)).toBe(code);
    }
  });

  it('reads in English with plurals', () => {
    setI18nLocale('en');
    expect(warningText('figures_not_described:1', translator)).toBe('1 image not recognized');
    expect(warningText('figures_not_described:3', translator)).toBe('3 images not recognized');
    expect(warningText('figures_unreadable:2', translator)).toBe('2 images unavailable');
    expect(warningText('ocr_skipped_pages:3,7', translator)).toBe('Pages not recognized: 3, 7');
    expect(warningText('ocr_rejected:OCR_DOWN', translator)).toBe('OCR unavailable: OCR_DOWN');
  });
});
