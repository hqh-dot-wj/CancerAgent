/**
 * 解析报告（parse_report）的读取与文案：页数、OCR 与图片识别的模型和花费、图片统计、告警码。
 * 文档状态、大小等列表格式在 documentFormat.ts。
 */

/** 一个原因下的图片数，顺序同后端给出的顺序 */
export interface FigureReason {
  reason: string;
  count: number;
}

/** 图片理解跑过之后，有内容的图各去了哪里（按处计数，knowledge-figures-v1.md 第 8.1 节） */
export interface FigureOutcome {
  described: number;
  /** 模型判为装饰图、丢掉的 */
  decorative: number;
  failed: number;
}

/** parse_report.figures：文档里的图片按去向分类计数 */
export interface FigureStats {
  found: number;
  /** 有内容、要交给模型识别的 */
  content: number;
  /** 装饰图、重复图的合计（不算丢信息，界面不展开） */
  filtered: number;
  /** 没取到原图的，按原因分 */
  unreadable: FigureReason[];
  /** 图片理解跑过才有；没开或还没跑时缺省 */
  outcome?: FigureOutcome;
}

/** parse_report.cleaning：分块前清洗去掉的字数，和当页眉页脚、水印、公众号样板文字删掉的行数 */
export interface CleaningStats {
  charsRemoved: number;
  pageEdges: number;
  watermarks: number;
  boilerplate: number;
}

/** 一项外部识别（OCR、图片识别）用到的模型和花费 */
export interface ModelSpend {
  /** 用到几个模型（主备、降级）时后端用逗号连起来 */
  model?: string;
  /** 元 */
  costCny?: number;
}

/** parse_report 里界面要展示的几项（knowledge-v1.md 第 4.6 节）；字段都可能缺省 */
export interface ParseSummary {
  /** 解析插件名（plugin），如 pdf、docx */
  parser?: string;
  /** 整份文件送了 OCR（ocr_whole_file）；只在为真时有值 */
  ocrWholeFile?: true;
  /** 分词器版本（analyzer_version） */
  analyzerVersion?: number;
  pagesTotal?: number;
  pagesLocal?: number;
  pagesOcr?: number;
  /** ocr_model、ocr_cost_cny；没走 OCR 时缺省 */
  ocr?: ModelSpend;
  /** 没有 figures 键（这种格式不统计图片、或是旧文档）或一张图都没有时缺省 */
  figures?: FigureStats;
  /** figures.model、figures.cost_cny（这一轮新调用的花费）；没进图片识别阶段时缺省 */
  figureSpend?: ModelSpend;
  /** 加了清洗统计之前分块的文档没有 cleaning，缺省 */
  cleaning?: CleaningStats;
  warnings: string[];
}

function numberField(report: Record<string, unknown>, key: string): number | undefined {
  const value = report[key];
  return typeof value === 'number' ? value : undefined;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 图片数只认非负整数，其余（缺省、字符串、负数、小数）一律当没有 */
function countOf(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : undefined;
}

function reasonsOf(value: unknown): FigureReason[] {
  if (!isRecord(value)) {
    return [];
  }
  return Object.entries(value).flatMap(([reason, raw]) => {
    const count = countOf(raw);
    return count ? [{ reason, count }] : [];
  });
}

function total(reasons: readonly FigureReason[]): number {
  return reasons.reduce((sum, item) => sum + item.count, 0);
}

function textOf(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() !== '' ? value : undefined;
}

function amountOf(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined;
}

/**
 * 模型名只认非空字符串，花费只认非负数。解析阶段没走 OCR 时也记 ocr_cost_cny: 0，
 * 所以花费只在有模型或不为 0 时算数；两样都没有时返回 undefined。
 */
function spendOf(model: unknown, cost: unknown): ModelSpend | undefined {
  const name = textOf(model);
  const amount = amountOf(cost);
  const costCny = name !== undefined || amount ? amount : undefined;
  return name === undefined && costCny === undefined ? undefined : { model: name, costCny };
}

function figureSpendOf(value: unknown): ModelSpend | undefined {
  return isRecord(value) ? spendOf(value.model, value.cost_cny) : undefined;
}

/** 以 described 判断图片理解跑没跑过；decorative、failed 缺省按 0。模型和花费由 figureSpendOf 取，用量不取 */
function outcomeOf(value: Record<string, unknown>): FigureOutcome | undefined {
  const described = countOf(value.described);
  if (described === undefined) {
    return undefined;
  }
  return {
    described,
    decorative: countOf(value.decorative) ?? 0,
    failed: countOf(value.failed) ?? 0,
  };
}

function figureStats(value: unknown): FigureStats | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  const found = countOf(value.found);
  if (!found) {
    return undefined;
  }
  return {
    found,
    content: countOf(value.content) ?? 0,
    filtered: total(reasonsOf(value.filtered)),
    unreadable: reasonsOf(value.unreadable),
    outcome: outcomeOf(value),
  };
}

/** 去掉的字数只认非负整数，不然整项当没有；三种行数缺省按 0 */
function cleaningOf(value: unknown): CleaningStats | undefined {
  if (!isRecord(value)) {
    return undefined;
  }
  const charsRemoved = countOf(value.chars_removed);
  if (charsRemoved === undefined) {
    return undefined;
  }
  return {
    charsRemoved,
    pageEdges: countOf(value.page_edges) ?? 0,
    watermarks: countOf(value.watermarks) ?? 0,
    boilerplate: countOf(value.boilerplate) ?? 0,
  };
}

/** 一项都没有时返回 undefined，抽屉里不显示解析报告这一块 */
export function parseSummary(
  report: Record<string, unknown> | null | undefined,
): ParseSummary | undefined {
  if (!report) {
    return undefined;
  }
  const warnings = Array.isArray(report.warnings) ? report.warnings : [];
  const summary: ParseSummary = {
    parser: textOf(report.plugin),
    ocrWholeFile: report.ocr_whole_file === true ? true : undefined,
    analyzerVersion: numberField(report, 'analyzer_version'),
    pagesTotal: numberField(report, 'pages_total'),
    pagesLocal: numberField(report, 'pages_local'),
    pagesOcr: numberField(report, 'pages_ocr'),
    ocr: spendOf(report.ocr_model, report.ocr_cost_cny),
    figures: figureStats(report.figures),
    figureSpend: figureSpendOf(report.figures),
    cleaning: cleaningOf(report.cleaning),
    warnings: warnings.filter((item): item is string => typeof item === 'string'),
  };
  const values = [
    summary.parser,
    summary.ocrWholeFile,
    summary.analyzerVersion,
    summary.pagesTotal,
    summary.pagesLocal,
    summary.pagesOcr,
    summary.ocr,
    summary.figures,
    summary.figureSpend,
    summary.cleaning,
  ];
  const empty = values.every((value) => value === undefined) && summary.warnings.length === 0;
  return empty ? undefined : summary;
}

/** 取带参数文案的函数（useI18n() 的 t 满足它）；参数里的 n 同时决定英文的单复数 */
export interface Translator {
  t(key: string, named: Record<string, unknown>): string;
}

const FIGURES = 'kbDocuments.figures';
const PART_SEPARATOR = ' · ';

/** 「未取到」的原因里有文案的几种；后端新加的原因先按原样显示 */
const UNREADABLE_REASONS: ReadonlySet<string> = new Set([
  'placeholder',
  'linked',
  'unsupported',
  'broken',
  'too_large',
  'over_limit',
]);

function reasonText({ reason, count }: FigureReason, i18n: Translator): string {
  return UNREADABLE_REASONS.has(reason)
    ? i18n.t(`${FIGURES}.reasons.${reason}`, { n: count })
    : `${reason} ${count}`;
}

/** 一项计数：文案键（kbDocuments.figures 下）与数目 */
type FigureCount = readonly [key: string, n: number];

/**
 * 有内容的图：没跑图片理解时只有「待识别」；跑过之后分成已识别、识别失败、未识别，
 * 未识别 = 有内容的 − 已识别 − 装饰图 − 识别失败（超出数量上限、超时、被网关拒绝的都在这里）。
 */
function contentCounts({ content, outcome }: FigureStats): FigureCount[] {
  if (!outcome) {
    return [['content', content]];
  }
  const { described, decorative, failed } = outcome;
  return [
    ['described', described],
    ['failed', failed],
    ['undescribed', content - described - decorative - failed],
  ];
}

/**
 * 如「14 处 · 已识别 2 · 识别失败 1 · 已过滤 10 · 未取到 1（占位图 1）」：
 * 为 0 的部分不显示；模型判出的装饰图并进「已过滤」；只有「未取到」展开原因。
 */
export function figuresText(figures: FigureStats, i18n: Translator): string {
  const counts: FigureCount[] = [
    ...contentCounts(figures),
    ['filtered', figures.filtered + (figures.outcome?.decorative ?? 0)],
  ];
  const parts = [
    i18n.t(`${FIGURES}.found`, { n: figures.found }),
    ...counts.filter(([, n]) => n > 0).map(([key, n]) => i18n.t(`${FIGURES}.${key}`, { n })),
  ];
  const unreadable = total(figures.unreadable);
  if (unreadable > 0) {
    const separator = i18n.t('kbDocuments.separator', {});
    const reasons = figures.unreadable.map((item) => reasonText(item, i18n)).join(separator);
    parts.push(i18n.t(`${FIGURES}.unreadable`, { n: unreadable, reasons }));
  }
  return parts.join(PART_SEPARATOR);
}

const DIGITS = /^\d+$/;

type WarningParams = (arg: string, i18n: Translator) => Record<string, unknown> | undefined;

function countParams(arg: string): Record<string, unknown> | undefined {
  return DIGITS.test(arg) ? { n: Number(arg) } : undefined;
}

function pagesParams(arg: string, i18n: Translator): Record<string, unknown> | undefined {
  const pages = arg.split(',').map((page) => page.trim());
  return pages.every((page) => DIGITS.test(page))
    ? { pages: pages.join(i18n.t('kbDocuments.separator', {})) }
    : undefined;
}

/** 网关拒绝的原因码里有文案的；其余原样显示 */
const REJECT_REASONS: ReadonlySet<string> = new Set([
  'MODEL_DATA_SOVEREIGNTY_VIOLATION',
  'MODEL_NOT_FOUND_OR_DISABLED',
  'MODEL_ROUTE_DISABLED',
  'MODEL_CAPABILITY_UNSUPPORTED',
  'MODEL_UPSTREAM_MODEL_NOT_FOUND',
  'DOC_PARSE_JOB_UNSUPPORTED',
  'OCR_ROUTE_MISSING',
  'PARSE_MODE_LOCAL',
]);

function reasonParams(arg: string, i18n: Translator): Record<string, unknown> | undefined {
  if (!arg) {
    return undefined;
  }
  const known = REJECT_REASONS.has(arg);
  return { reason: known ? i18n.t(`kbDocuments.rejectReasons.${arg}`, {}) : arg };
}

/** 告警码形如「名称:参数」；参数对不上格式的按原样显示 */
const WARNING_PARAMS: ReadonlyMap<string, WarningParams> = new Map<string, WarningParams>([
  ['figures_not_described', countParams],
  ['figures_unreadable', countParams],
  ['figures_failed', countParams],
  ['figures_rejected', reasonParams],
  ['ocr_skipped_pages', pagesParams],
  ['ocr_rejected', reasonParams],
  ['manual_overridden', countParams],
  ['noise_high', countParams],
]);

/** 告警码翻成文案，如 ocr_skipped_pages:3,7 →「第 3、7 页未识别」；不认识的码原样显示 */
export function warningText(code: string, i18n: Translator): string {
  const colon = code.indexOf(':');
  if (colon === -1) {
    return code;
  }
  const name = code.slice(0, colon);
  const params = WARNING_PARAMS.get(name)?.(code.slice(colon + 1), i18n);
  return params ? i18n.t(`kbDocuments.warningCodes.${name}`, params) : code;
}
