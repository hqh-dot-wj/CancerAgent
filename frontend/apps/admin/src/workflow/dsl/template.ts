/**
 * 模板切分（agent-v1.md 第 2.6 节）：只认占位符，不求值。后端是 app/agent/dsl/template.py，
 * 两边用同一条正则，识别样例在 docs/api/dsl-fixtures/ 里。
 */

/** 占位符 {{#命名空间.名字#}}：命名空间是 sys、conv、start 或节点 id */
export const PLACEHOLDER_SOURCE = String.raw`\{\{#([a-z][a-z0-9_]{0,31})\.([a-z][a-z0-9_]{0,63})#\}\}`;

export interface TextSegment {
  readonly kind: 'text';
  readonly text: string;
  readonly from: number;
  readonly to: number;
}

export interface RefSegment {
  readonly kind: 'ref';
  readonly namespace: string;
  readonly name: string;
  /** 原文，如 {{#agent.text#}} */
  readonly raw: string;
  /** 在原文里的位置，[from, to)；模板编辑器按它画标签 */
  readonly from: number;
  readonly to: number;
}

export type TemplateSegment = TextSegment | RefSegment;

/** 每次新建一个带 g 标志的正则：共用一个会因 lastIndex 串状态 */
export function placeholderRegExp(): RegExp {
  return new RegExp(PLACEHOLDER_SOURCE, 'g');
}

function textSegment(text: string, from: number, to: number): TextSegment {
  return { kind: 'text', text: text.slice(from, to), from, to };
}

/** 切成文字段和占位符段；相邻的文字合并，不匹配正则的花括号留在文字段里；空串返回 [] */
export function parseTemplate(text: string): readonly TemplateSegment[] {
  const segments: TemplateSegment[] = [];
  let cursor = 0;
  for (const match of text.matchAll(placeholderRegExp())) {
    const [raw, namespace = '', name = ''] = match;
    const from = match.index;
    // 文字段只出现在两个占位符之间，相邻的文字自然是一段
    if (from > cursor) {
      segments.push(textSegment(text, cursor, from));
    }
    cursor = from + raw.length;
    segments.push({ kind: 'ref', namespace, name, raw, from, to: cursor });
  }
  if (cursor < text.length) {
    segments.push(textSegment(text, cursor, text.length));
  }
  return segments;
}

/** 模板引用的变量，(namespace, name)，按第一次出现去重 */
export function templateRefs(text: string): readonly (readonly [string, string])[] {
  const refs = new Map<string, readonly [string, string]>();
  for (const [raw, namespace = '', name = ''] of text.matchAll(placeholderRegExp())) {
    // 同一个变量的原文唯一，用原文去重
    if (!refs.has(raw)) {
      refs.set(raw, [namespace, name]);
    }
  }
  return [...refs.values()];
}
