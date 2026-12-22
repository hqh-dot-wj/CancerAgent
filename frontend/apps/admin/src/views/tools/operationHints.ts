import type { OperationAnnotationsOut, ToolhubWarning } from '@/api/tools';

/**
 * 操作的提示（docs/design/toolhub-v1.md 3.6、3.7、3.4）：
 * - annotations 只作参考，标成小标签：只读、破坏性、幂等、访问外部，只标服务明确写了 true 的；
 * - 操作级的 warnings：suspicious_text 标「描述可疑」，description_truncated 标「描述已截断」；
 * - 工具级的 warnings（超过 200 个操作、定义不合规被跳过）写成一句话。
 * 文案：tools.hints.<键>、tools.warnings.<code>、tools.warnings.reasons.<reason>。
 */

export type AnnotationHint = 'readOnly' | 'destructive' | 'idempotent' | 'openWorld';

const ANNOTATION_FIELDS: readonly (readonly [keyof OperationAnnotationsOut, AnnotationHint])[] = [
  ['read_only_hint', 'readOnly'],
  ['destructive_hint', 'destructive'],
  ['idempotent_hint', 'idempotent'],
  ['open_world_hint', 'openWorld'],
];

export function annotationHints(
  annotations: OperationAnnotationsOut | null | undefined,
): AnnotationHint[] {
  if (!annotations) {
    return [];
  }
  return ANNOTATION_FIELDS.filter(([field]) => annotations[field] === true).map(([, hint]) => hint);
}

/** 描述可疑的一处：出现在哪（title、description、参数的描述）、命中的片段 */
export interface SuspiciousHit {
  field: string;
  snippet: string;
}

function param(warning: ToolhubWarning, key: string): string {
  const value = warning.params?.[key];
  return value === undefined ? '' : String(value);
}

export function suspiciousHits(warnings: readonly ToolhubWarning[] | undefined): SuspiciousHit[] {
  return (warnings ?? [])
    .filter((warning) => warning.code === 'suspicious_text')
    .map((warning) => ({ field: param(warning, 'field'), snippet: param(warning, 'snippet') }));
}

/** 描述被截断时原来的字符数；没截断时为 undefined */
export function truncatedLength(
  warnings: readonly ToolhubWarning[] | undefined,
): string | undefined {
  const found = (warnings ?? []).find((warning) => warning.code === 'description_truncated');
  return found ? param(found, 'length') : undefined;
}

/** 取文案要用的两个函数（useI18n() 的返回值满足它） */
export interface HintTranslator {
  t(key: string, named?: Record<string, unknown>): string;
  te(key: string): boolean;
}

function reasonText(reason: string, i18n: HintTranslator): string {
  const key = `tools.warnings.reasons.${reason}`;
  return i18n.te(key) ? i18n.t(key) : reason;
}

/** 工具级提示的一句话；后端新加了、前端还没有文案的 code 原样显示 */
export function toolWarningText(warning: ToolhubWarning, i18n: HintTranslator): string {
  if (warning.code === 'too_many_operations') {
    return i18n.t('tools.warnings.too_many_operations', { limit: param(warning, 'limit') });
  }
  if (warning.code === 'definition_skipped') {
    return i18n.t('tools.warnings.definition_skipped', {
      operation: param(warning, 'operation'),
      reason: reasonText(param(warning, 'reason'), i18n),
    });
  }
  return warning.code;
}
