import type { OperationDefinitionOut } from '@/api/tools';

/**
 * 复核时的对比（docs/design/toolhub-v1.md 3.5）：描述逐行比较，schema、annotations 按键排序后的 JSON 逐行比较。
 * 纯函数；OperationDiff.vue 按行渲染。
 */

export type DiffKind = 'same' | 'added' | 'removed' | 'skipped';

/** 一行；skipped 是折叠掉的 count 行没变的内容 */
export interface DiffLine {
  kind: DiffKind;
  text: string;
  count?: number;
}

export const DEFINITION_SECTIONS = [
  'title',
  'description',
  'input_schema',
  'output_schema',
  'annotations',
] as const;

export type DefinitionSection = (typeof DEFINITION_SECTIONS)[number];

export interface SectionDiff {
  section: DefinitionSection;
  lines: DiffLine[];
}

/** 去掉相同的头尾后，中间超过这么多格（旧行数 × 新行数）时不求最长公共子序列，整段算删掉再加上 */
const MAX_CELLS = 250000;
/** 改动前后保留几行没变的内容，其余折叠 */
export const CONTEXT_LINES = 3;

function splitLines(text: string): string[] {
  return text === '' ? [] : text.split('\n');
}

function prefixLength(a: readonly string[], b: readonly string[]): number {
  let n = 0;
  while (n < a.length && n < b.length && a[n] === b[n]) {
    n += 1;
  }
  return n;
}

function suffixLength(a: readonly string[], b: readonly string[]): number {
  let n = 0;
  while (n < a.length && n < b.length && a[a.length - 1 - n] === b[b.length - 1 - n]) {
    n += 1;
  }
  return n;
}

/** 最长公共子序列的长度表：cell(i, j) 是 a[i..] 与 b[j..] 的 */
function lcsTable(a: readonly string[], b: readonly string[]): (i: number, j: number) => number {
  const width = b.length + 1;
  const cells = new Uint32Array((a.length + 1) * width);
  const cell = (i: number, j: number): number => cells[i * width + j] ?? 0;
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      const same = a[i] === b[j];
      cells[i * width + j] = same
        ? cell(i + 1, j + 1) + 1
        : Math.max(cell(i + 1, j), cell(i, j + 1));
    }
  }
  return cell;
}

function lines(kind: DiffKind, texts: readonly string[]): DiffLine[] {
  return texts.map((text) => ({ kind, text }));
}

function middleDiff(a: readonly string[], b: readonly string[]): DiffLine[] {
  if (a.length * b.length > MAX_CELLS) {
    return [...lines('removed', a), ...lines('added', b)];
  }
  const cell = lcsTable(a, b);
  const out: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      out.push({ kind: 'same', text: a[i] ?? '' });
      i += 1;
      j += 1;
    } else if (cell(i + 1, j) >= cell(i, j + 1)) {
      out.push({ kind: 'removed', text: a[i] ?? '' });
      i += 1;
    } else {
      out.push({ kind: 'added', text: b[j] ?? '' });
      j += 1;
    }
  }
  return [...out, ...lines('removed', a.slice(i)), ...lines('added', b.slice(j))];
}

/** 逐行对比：先去掉相同的头尾，中间按最长公共子序列；删除行排在同一处的新增行前面 */
export function lineDiff(before: string, after: string): DiffLine[] {
  const a = splitLines(before);
  const b = splitLines(after);
  const head = prefixLength(a, b);
  const tail = suffixLength(a.slice(head), b.slice(head));
  return [
    ...lines('same', a.slice(0, head)),
    ...middleDiff(a.slice(head, a.length - tail), b.slice(head, b.length - tail)),
    ...lines('same', a.slice(a.length - tail)),
  ];
}

/** 离改动超过 context 行的没变的内容折叠成一行 skipped */
export function collapse(diff: readonly DiffLine[], context = CONTEXT_LINES): DiffLine[] {
  const changed = diff.flatMap((line, index) => (line.kind === 'same' ? [] : [index]));
  const near = (index: number) => changed.some((at) => Math.abs(at - index) <= context);
  const out: DiffLine[] = [];
  let skipped = 0;
  diff.forEach((line, index) => {
    if (line.kind !== 'same' || near(index)) {
      if (skipped > 0) {
        out.push({ kind: 'skipped', text: '', count: skipped });
        skipped = 0;
      }
      out.push(line);
    } else {
      skipped += 1;
    }
  });
  return skipped > 0 ? [...out, { kind: 'skipped', text: '', count: skipped }] : out;
}

function sortKeys(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(sortKeys);
  }
  if (value !== null && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    return Object.fromEntries(
      Object.keys(record)
        .sort()
        .map((key) => [key, sortKeys(record[key])]),
    );
  }
  return value;
}

/** 键按字母序、缩进 2 的 JSON：只因键的顺序不同不算变了 */
export function stableJson(value: unknown): string {
  return JSON.stringify(sortKeys(value), null, 2);
}

function sectionText(
  definition: OperationDefinitionOut | null | undefined,
  section: DefinitionSection,
): string {
  const value = definition?.[section];
  if (value === null || value === undefined) {
    return '';
  }
  return typeof value === 'string' ? value : stableJson(value);
}

/** 已复核定义 → 当前定义：只列有变化的部分，没变的行只留改动前后几行 */
export function definitionDiff(
  before: OperationDefinitionOut | null | undefined,
  after: OperationDefinitionOut,
): SectionDiff[] {
  return DEFINITION_SECTIONS.flatMap((section) => {
    const old = sectionText(before, section);
    const next = sectionText(after, section);
    return old === next ? [] : [{ section, lines: collapse(lineDiff(old, next)) }];
  });
}

/** 复核确认框里的描述对比（全文，不折叠）；新出现的操作没有已复核定义，全是新增行 */
export function descriptionDiff(
  before: OperationDefinitionOut | null | undefined,
  after: OperationDefinitionOut,
): DiffLine[] {
  return lineDiff(before?.description ?? '', after.description ?? '');
}
