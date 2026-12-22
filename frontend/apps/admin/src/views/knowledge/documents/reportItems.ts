import {
  type CleaningStats,
  figuresText,
  type ModelSpend,
  type ParseSummary,
  type Translator,
} from './parseReportFormat';

/** 解析报告一行放三格，如总页数、本地页数、OCR 页数 */
export const REPORT_COLUMNS = 3;

/** 花费最多保留 6 位小数，与后端写进 parse_report 的精度一致 */
const COST_DIGITS = 6;

const DETAIL = 'kbDocuments.detail';

/** 解析报告里的一格；标签的文案键是 kbDocuments.detail.<key> */
export interface ReportItem {
  key: string;
  label: string;
  value: string;
  span: number;
  /** 悬停说明（构成），如清洗删掉的各类行数；没有时不出现 */
  detail?: string;
}

type Cell = readonly [key: string, value: string | number | undefined];
type FilledCell = readonly [key: string, value: string | number];

/** 如「0.0024 元」：去掉末尾多余的 0 */
export function formatCny(amount: number, i18n: Translator): string {
  return i18n.t(`${DETAIL}.cny`, { amount: String(Number(amount.toFixed(COST_DIGITS))) });
}

/**
 * 有值的格子排成一整行：每格占一列，最后一格占满剩下的列。
 * ElDescriptions 遇到上一行没排满、这一格又放不下时，会把它压窄塞进上一行，所以每行都要自己排满。
 */
function filledRow(cells: readonly Cell[], i18n: Translator): ReportItem[] {
  const present = cells.filter((cell): cell is FilledCell => cell[1] !== undefined);
  return present.map(([key, value], index) => ({
    key,
    label: i18n.t(`${DETAIL}.${key}`, {}),
    value: String(value),
    span: index === present.length - 1 ? REPORT_COLUMNS - index : 1,
  }));
}

/** 模型、花费一行；prefix 是 ocr 或 figure，对应 ocrModel、ocrCost 等文案键 */
function spendRow(spend: ModelSpend | undefined, prefix: string, i18n: Translator): ReportItem[] {
  if (!spend) {
    return [];
  }
  const models = spend.model?.split(',').join(i18n.t('kbDocuments.separator', {}));
  const cost = spend.costCny === undefined ? undefined : formatCny(spend.costCny, i18n);
  return filledRow(
    [
      [`${prefix}Model`, models],
      [`${prefix}Cost`, cost],
    ],
    i18n,
  );
}

function figuresRow(summary: ParseSummary, i18n: Translator): ReportItem[] {
  if (!summary.figures) {
    return [];
  }
  const label = i18n.t(`${DETAIL}.figures`, {});
  const value = figuresText(summary.figures, i18n);
  return [{ key: 'figures', label, value, span: REPORT_COLUMNS }];
}

/** 清洗删掉的三类行，文案键是 kbDocuments.cleaning.<字段> */
const CLEANING_LINES = ['pageEdges', 'watermarks', 'boilerplate'] as const;
const PART_SEPARATOR = ' · ';

/** 「清洗去除 1234 字」占一整行；悬停列出删掉的页眉页脚、水印、样板文字行数，为 0 的不列 */
function cleaningRow(cleaning: CleaningStats | undefined, i18n: Translator): ReportItem[] {
  if (!cleaning) {
    return [];
  }
  const parts = CLEANING_LINES.filter((field) => cleaning[field] > 0).map((field) =>
    i18n.t(`kbDocuments.cleaning.${field}`, { n: cleaning[field] }),
  );
  return [
    {
      key: 'cleaning',
      label: i18n.t(`${DETAIL}.cleaning`, {}),
      value: i18n.t(`${DETAIL}.charsRemoved`, { n: cleaning.charsRemoved }),
      span: REPORT_COLUMNS,
      detail: parts.length > 0 ? parts.join(PART_SEPARATOR) : undefined,
    },
  ];
}

/**
 * 解析报告的各格（警告另外渲染成标签，排在最后）：解析器、整份 OCR、分析器版本一行，页数一行，
 * OCR 的模型和花费一行，图片统计占一整行，图片识别的模型和花费一行，清洗统计占一整行。
 * 没有值的格子不出现，整行都没有值时这一行不出现。
 */
export function reportItems(summary: ParseSummary, i18n: Translator): ReportItem[] {
  const parsing: Cell[] = [
    ['parser', summary.parser],
    ['ocrWholeFile', summary.ocrWholeFile ? i18n.t(`${DETAIL}.yes`, {}) : undefined],
    ['analyzerVersion', summary.analyzerVersion],
  ];
  const pages: Cell[] = [
    ['pagesTotal', summary.pagesTotal],
    ['pagesLocal', summary.pagesLocal],
    ['pagesOcr', summary.pagesOcr],
  ];
  return [
    ...filledRow(parsing, i18n),
    ...filledRow(pages, i18n),
    ...spendRow(summary.ocr, 'ocr', i18n),
    ...figuresRow(summary, i18n),
    ...spendRow(summary.figureSpend, 'figure', i18n),
    ...cleaningRow(summary.cleaning, i18n),
  ];
}
