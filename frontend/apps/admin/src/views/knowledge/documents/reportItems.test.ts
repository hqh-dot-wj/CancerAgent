import { afterEach, describe, expect, it } from 'vitest';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import { type ParseSummary, parseSummary, type Translator } from './parseReportFormat';
import { formatCny, REPORT_COLUMNS, reportItems } from './reportItems';

const translator: Translator = { t: (key, named) => i18n.global.t(key, named) };

function summary(report: Record<string, unknown>): ParseSummary {
  const parsed = parseSummary(report);
  if (!parsed) {
    throw new Error('nothing to show');
  }
  return parsed;
}

/** 每格的「标签: 值 / 占几列」，便于一眼看出排版 */
function cells(report: Record<string, unknown>): string[] {
  return reportItems(summary(report), translator).map(
    ({ label, value, span }) => `${label}: ${value} / ${span}`,
  );
}

/** 按 ElDescriptions 的排法，每 REPORT_COLUMNS 列一行，看每行是不是正好排满 */
function rowsFilled(report: Record<string, unknown>): boolean {
  const total = reportItems(summary(report), translator).reduce((sum, item) => {
    const room = REPORT_COLUMNS - (sum % REPORT_COLUMNS);
    return item.span > room ? Number.NaN : sum + item.span;
  }, 0);
  return total % REPORT_COLUMNS === 0;
}

describe('reportItems', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it('shows the model and cost of OCR and of image recognition on rows of their own', () => {
    const report = {
      pages_total: 12,
      pages_local: 10,
      pages_ocr: 2,
      ocr_model: 'paddle-vl-parser',
      ocr_cost_cny: 0.32,
      figures: { found: 4, content: 4, described: 4, model: 'qwen-vl-max', cost_cny: 0.0024 },
    };
    expect(cells(report)).toEqual([
      '总页数: 12 / 1',
      '本地页数: 10 / 1',
      'OCR 页数: 2 / 1',
      'OCR 模型: paddle-vl-parser / 1',
      'OCR 花费: 0.32 元 / 2',
      '图片: 4 处 · 已识别 4 / 3',
      '图片识别模型: qwen-vl-max / 1',
      '图片识别花费: 0.0024 元 / 2',
    ]);
    expect(rowsFilled(report)).toBe(true);
  });

  it('leaves out OCR cost for local parsing, where it is recorded as 0 without a model', () => {
    const report = {
      pages_total: 3,
      pages_local: 3,
      pages_ocr: 0,
      ocr_model: null,
      ocr_cost_cny: 0,
    };
    expect(cells(report)).toEqual(['总页数: 3 / 1', '本地页数: 3 / 1', 'OCR 页数: 0 / 1']);
  });

  it('shows a zero cost next to a model: earlier descriptions were reused', () => {
    const report = {
      figures: { found: 2, content: 2, described: 2, model: 'qwen-vl-max', cost_cny: 0 },
    };
    expect(cells(report)).toEqual([
      '图片: 2 处 · 已识别 2 / 3',
      '图片识别模型: qwen-vl-max / 1',
      '图片识别花费: 0 元 / 2',
    ]);
  });

  it('lets the last cell of a row take what is left, so later rows start on their own', () => {
    // 没走 OCR 却退回本地时只剩花费；页数只有一项
    const report = {
      pages_total: 5,
      ocr_model: null,
      ocr_cost_cny: 0.12,
      figures: { found: 1, content: 1, described: 0, failed: 1, cost_cny: 0.001 },
    };
    expect(cells(report)).toEqual([
      '总页数: 5 / 3',
      'OCR 花费: 0.12 元 / 3',
      '图片: 1 处 · 识别失败 1 / 3',
      '图片识别花费: 0.001 元 / 3',
    ]);
    expect(rowsFilled(report)).toBe(true);
  });

  it('joins several models and ignores values of the wrong type', () => {
    const report = {
      pages_total: 1,
      ocr_model: 'paddle-vl-parser,mineru',
      ocr_cost_cny: '0.3',
      figures: { found: 1, content: 1, described: 1, model: '  ', cost_cny: -1 },
    };
    expect(cells(report)).toEqual([
      '总页数: 1 / 3',
      'OCR 模型: paddle-vl-parser、mineru / 3',
      '图片: 1 处 · 已识别 1 / 3',
    ]);
  });

  it('puts the parser, whole-file OCR and analyzer version on the first row', () => {
    const report = { plugin: 'pdf', ocr_whole_file: true, analyzer_version: 3, pages_total: 4 };
    expect(cells(report)).toEqual([
      '解析器: pdf / 1',
      '整份 OCR: 是 / 1',
      '分析器版本: 3 / 1',
      '总页数: 4 / 3',
    ]);
    expect(cells({ plugin: 'text', ocr_whole_file: false, pages_total: 1 })).toEqual([
      '解析器: text / 3',
      '总页数: 1 / 3',
    ]);
  });

  it('puts what cleaning removed on a row of its own, with the removed lines as its detail', () => {
    const report = {
      pages_total: 3,
      cleaning: {
        chars_in: 5000,
        chars_removed: 1234,
        page_edges: 3,
        watermarks: 0,
        boilerplate: 2,
      },
    };
    const items = reportItems(summary(report), translator);
    expect(cells(report)).toEqual(['总页数: 3 / 3', '清洗去除: 1234 字 / 3']);
    expect(items.at(-1)?.detail).toBe('页眉页脚 3 行 · 样板文字 2 行');
    expect(rowsFilled(report)).toBe(true);

    const clean = reportItems(summary({ cleaning: { chars_removed: 0 } }), translator);
    expect(clean.map(({ value, detail }) => [value, detail])).toEqual([['0 字', undefined]]);
    setI18nLocale('en');
    const english = reportItems(
      summary({ cleaning: { chars_removed: 1, watermarks: 2 } }),
      translator,
    );
    expect(english.map(({ label, value, detail }) => [label, value, detail])).toEqual([
      ['Cleaned out', '1 character', '2 watermark lines'],
    ]);
  });

  it('formats costs without trailing zeros and in English', () => {
    expect(formatCny(0.0024, translator)).toBe('0.0024 元');
    expect(formatCny(0.1 + 0.2, translator)).toBe('0.3 元');
    expect(formatCny(1.5, translator)).toBe('1.5 元');
    setI18nLocale('en');
    expect(formatCny(0.32, translator)).toBe('0.32 CNY');
    expect(cells({ ocr_model: 'paddle-vl-parser', ocr_cost_cny: 0.32 })).toEqual([
      'OCR model: paddle-vl-parser / 1',
      'OCR cost: 0.32 CNY / 2',
    ]);
  });
});
