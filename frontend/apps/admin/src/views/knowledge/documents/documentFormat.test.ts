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

  it('reads what image recognition did once it has run, and its model and cost apart', () => {
    const summary = parseSummary({
      figures: {
        found: 14,
        content: 6,
        filtered: { small: 7 },
        unreadable: { placeholder: 1 },
        described: 3,
        decorative: 1,
        failed: 1,
        model: 'qwen-vl-max',
        tokens_in: 812,
        tokens_out: 260,
        cost_cny: 0.0024,
      },
    });
    expect(summary?.figures).toStrictEqual({
      found: 14,
      content: 6,
      filtered: 7,
      unreadable: [{ reason: 'placeholder', count: 1 }],
      outcome: { described: 3, decorative: 1, failed: 1 },
    });
    expect(summary?.figureSpend).toStrictEqual({ model: 'qwen-vl-max', costCny: 0.0024 });
    // decorative、failed 缺省按 0
    expect(
      parseSummary({ figures: { found: 2, content: 2, described: 0 } })?.figures?.outcome,
    ).toEqual({ described: 0, decorative: 0, failed: 0 });
  });

  it('reads a model and a cost only when there is something to show', () => {
    const ocr = (model: unknown, cost: unknown) =>
      parseSummary({ pages_total: 1, ocr_model: model, ocr_cost_cny: cost })?.ocr;
    expect(ocr('paddle-vl-parser', 0.32)).toEqual({ model: 'paddle-vl-parser', costCny: 0.32 });
    // 解析阶段没走 OCR 也记 ocr_cost_cny: 0
    expect(ocr(null, 0)).toBeUndefined();
    // 退回本地：没有模型，已经花掉的照记
    expect(ocr(null, 0.12)).toEqual({ model: undefined, costCny: 0.12 });
    expect(ocr('paddle-vl-parser', 0)).toEqual({ model: 'paddle-vl-parser', costCny: 0 });
    expect(ocr('', -1)).toBeUndefined();
    expect(ocr(' ', Number.NaN)).toBeUndefined();
    expect(ocr(3, '0.32')).toBeUndefined();
    // 只有花费也算一项，解析报告照样显示
    expect(parseSummary({ ocr_model: null, ocr_cost_cny: 0.12 })).toBeDefined();
  });

  it('treats the figures as not yet recognized without a usable described count', () => {
    for (const described of [undefined, null, '3', -1, 1.5]) {
      const summary = parseSummary({
        figures: { found: 3, content: 3, described, decorative: 1, failed: 1 },
      });
      expect(summary?.figures?.outcome, String(described)).toBeUndefined();
    }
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

  it('splits the figures with content by what image recognition made of them', () => {
    const full = figures({
      found: 14,
      content: 6,
      filtered: 7,
      unreadable: [{ reason: 'placeholder', count: 1 }],
      outcome: { described: 3, decorative: 1, failed: 1 },
    });
    // 未识别 = 6 − 3 − 1 − 1；装饰图并进「已过滤」：7 + 1
    expect(figuresText(full, translator)).toBe(
      '14 处 · 已识别 3 · 识别失败 1 · 未识别 1 · 已过滤 8 · 未取到 1（占位图 1）',
    );
    const done = { described: 3, decorative: 0, failed: 0 };
    expect(figuresText(figures({ found: 3, content: 3, outcome: done }), translator)).toBe(
      '3 处 · 已识别 3',
    );
  });

  it('says not recognized instead of pending once image recognition has run', () => {
    // 被网关拒绝、整份没识别：一处都没变成文字
    const none = { described: 0, decorative: 0, failed: 0 };
    expect(figuresText(figures({ found: 2, content: 2, outcome: none }), translator)).toBe(
      '2 处 · 未识别 2',
    );
    const decorative = { described: 0, decorative: 2, failed: 0 };
    expect(figuresText(figures({ found: 2, content: 2, outcome: decorative }), translator)).toBe(
      '2 处 · 已过滤 2',
    );
    // 计数对不上（识别的比有内容的还多）时不出现负数
    const over = { described: 3, decorative: 0, failed: 0 };
    expect(
      figuresText(figures({ found: 3, content: 2, filtered: 1, outcome: over }), translator),
    ).toBe('3 处 · 已识别 3 · 已过滤 1');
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
    const outcome = { described: 1, decorative: 1, failed: 1 };
    expect(figuresText(figures({ found: 6, content: 4, filtered: 2, outcome }), translator)).toBe(
      '6 images · recognized 1 · failed 1 · not recognized 1 · filtered 3',
    );
  });
});

describe('warningText', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it('translates known warning codes', () => {
    expect(warningText('figures_not_described:3', translator)).toBe('3 处图片未识别');
    expect(warningText('figures_unreadable:1', translator)).toBe('1 处图片未取到');
    expect(warningText('figures_failed:2', translator)).toBe('2 处图片识别失败');
    expect(warningText('figures_rejected:MODEL_DATA_SOVEREIGNTY_VIOLATION', translator)).toBe(
      '图片识别不可用：未允许外发',
    );
    expect(warningText('figures_rejected:MODEL_UPSTREAM_MODEL_NOT_FOUND', translator)).toBe(
      '图片识别不可用：供应商已没有这个模型',
    );
    // 没有文案的原因码原样带出
    expect(warningText('figures_rejected:SOMETHING_NEW', translator)).toBe(
      '图片识别不可用：SOMETHING_NEW',
    );
    expect(warningText('ocr_skipped_pages:3,7', translator)).toBe('第 3、7 页未识别');
    expect(warningText('ocr_skipped_pages:12', translator)).toBe('第 12 页未识别');
    expect(warningText('ocr_rejected:MODEL_NOT_FOUND_OR_DISABLED', translator)).toBe(
      'OCR 不可用：模型已停用或已删除',
    );
  });

  it('shows unknown or malformed codes as they are', () => {
    for (const code of [
      'pdf_outline_missing',
      'something_new:1',
      'figures_not_described',
      'figures_not_described:x',
      'figures_unreadable:-1',
      'figures_failed',
      'figures_failed:x',
      'figures_rejected:',
      'figures_rejected',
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
    expect(warningText('figures_failed:1', translator)).toBe('1 image failed recognition');
    expect(warningText('figures_failed:4', translator)).toBe('4 images failed recognition');
    expect(warningText('figures_rejected:MODEL_DOWN', translator)).toBe(
      'Image recognition unavailable: MODEL_DOWN',
    );
    expect(warningText('ocr_skipped_pages:3,7', translator)).toBe('Pages not recognized: 3, 7');
    expect(warningText('ocr_rejected:OCR_DOWN', translator)).toBe('OCR unavailable: OCR_DOWN');
  });
});
