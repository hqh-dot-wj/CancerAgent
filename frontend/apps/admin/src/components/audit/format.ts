import { EMPTY_VALUE } from '@agent-platform/shared';
import type { AuditLogFilters, AuditLogOut, AuditOutcome } from '@/api/audit';
import type { StatusTone } from '@/components/common/types';
import { AUDIT_ACTIONS, AUDIT_CATEGORIES, categoryOf } from './catalog';

/** 取文案要用的两个函数（useI18n() 的返回值满足它） */
export interface Translator {
  t(key: string): string;
  te(key: string): boolean;
}

/** 固定的筛选条件：嵌到资源详情页时由调用方给出，不显示控件但总会带上 */
export interface AuditFixedFilters {
  resource_type?: string;
  resource_id?: string;
  actor?: string;
}

/** 筛选控件的当前值；空串、undefined 表示不筛 */
export interface AuditFilterValues {
  actor: string;
  category?: string;
  action?: string;
  outcome?: AuditOutcome;
  resource_type?: string;
  /** 日期控件的本地时间 [开始, 结束]（控件要可变数组，不能标 readonly） */
  range?: [Date, Date] | null;
}

export const OUTCOME_TONES: Readonly<Record<AuditOutcome, StatusTone>> = {
  success: 'success',
  failure: 'warning',
  denied: 'danger',
};

export const AUDIT_OUTCOMES = Object.keys(OUTCOME_TONES) as AuditOutcome[];

const SECOND_MS = 1000;
const LAST_HOUR = 23;
const LAST_MINUTE = 59;
const LAST_SECOND = 59;

/** 日期范围控件只选日期时的时刻：开始取当天 00:00:00，结束取当天 23:59:59（只用时分秒） */
export const RANGE_DEFAULT_TIME: [Date, Date] = [
  new Date(0, 0, 1, 0, 0, 0),
  new Date(0, 0, 1, LAST_HOUR, LAST_MINUTE, LAST_SECOND),
];

function labelOr(i18n: Translator, key: string, fallback: string): string {
  return i18n.te(key) ? i18n.t(key) : fallback;
}

/** 动作的中文名；没有文案时显示原始 code */
export function actionLabel(action: string, i18n: Translator): string {
  return labelOr(i18n, `audit.actions.${action}`, action);
}

export function categoryLabel(category: string, i18n: Translator): string {
  return labelOr(i18n, `audit.categories.${category}`, category);
}

export function resourceTypeLabel(type: string, i18n: Translator): string {
  return labelOr(i18n, `audit.resourceTypes.${type}`, type);
}

export function outcomeLabel(outcome: string, i18n: Translator): string {
  return labelOr(i18n, `audit.outcomes.${outcome}`, outcome);
}

/** 操作人：用户显示写入时的姓名快照（没有时退回 id）；匿名、系统显示类别名 */
export function actorLabel(
  log: Pick<AuditLogOut, 'actor_type' | 'actor_name' | 'actor_id'>,
  i18n: Translator,
): string {
  if (log.actor_type === 'user') {
    return log.actor_name || log.actor_id || EMPTY_VALUE;
  }
  return labelOr(i18n, `audit.actorTypes.${log.actor_type}`, log.actor_type);
}

/** 资源列：类型名 + 名称（没有名称时用 id）；都没有时名称为 EMPTY_VALUE */
export function resourceParts(
  log: Pick<AuditLogOut, 'resource_type' | 'resource_name' | 'resource_id'>,
  i18n: Translator,
): { type: string; name: string } {
  const type = log.resource_type ? resourceTypeLabel(log.resource_type, i18n) : '';
  const name = log.resource_name || log.resource_id || '';
  return { type, name: name || (type ? '' : EMPTY_VALUE) };
}

export interface SummaryEntry {
  key: string;
  value: string;
  /** 多行 JSON，用等宽块显示 */
  block: boolean;
}

function isPrimitive(value: unknown): value is string | number | boolean {
  return ['string', 'number', 'boolean'].includes(typeof value);
}

function summaryValue(value: unknown): Omit<SummaryEntry, 'key'> {
  if (value === null || value === undefined) {
    return { value: EMPTY_VALUE, block: false };
  }
  if (Array.isArray(value) && value.every(isPrimitive)) {
    return { value: value.join(', ') || EMPTY_VALUE, block: false };
  }
  if (typeof value === 'object') {
    return { value: JSON.stringify(value, null, 2), block: true };
  }
  return { value: String(value), block: false };
}

/** summary 按键值展示：简单值原样，简单值数组用逗号连接，其余格式化成 JSON */
export function summaryEntries(summary: Readonly<Record<string, unknown>> | null | undefined) {
  return Object.entries(summary ?? {}).map(([key, value]): SummaryEntry => ({
    key,
    ...summaryValue(value),
  }));
}

/**
 * 本地选择的时间 → 带时区的 ISO（toISOString）。后端范围是 [since, until)，
 * 而日期控件精确到秒、显示的结束时间是含在内的，所以 until 取结束时间所在秒的下一秒。
 */
export function toTimeRange(range: AuditFilterValues['range']): {
  since?: string;
  until?: string;
} {
  if (!range) {
    return {};
  }
  const [start, end] = range;
  const endSecond = Math.floor(end.getTime() / SECOND_MS) * SECOND_MS;
  return {
    since: start.toISOString(),
    until: new Date(endSecond + SECOND_MS).toISOString(),
  };
}

function firstFilled(...values: (string | null | undefined)[]): string | undefined {
  return values.map((value) => value?.trim()).find(Boolean);
}

/** 控件值与固定条件合成接口参数；固定条件优先，空值不传 */
export function buildAuditFilters(
  values: AuditFilterValues,
  fixed: AuditFixedFilters,
): AuditLogFilters {
  return {
    actor: firstFilled(fixed.actor, values.actor),
    category: firstFilled(values.category),
    action: firstFilled(values.action),
    outcome: values.outcome || undefined,
    resource_type: firstFilled(fixed.resource_type, values.resource_type),
    resource_id: firstFilled(fixed.resource_id),
    ...toTimeRange(values.range),
  };
}

/** 选了类别后，不属于该类别的已选动作要清掉 */
export function actionFits(action: string, category: string | undefined): boolean {
  return !category || categoryOf(action) === category;
}

export interface ActionGroup {
  category: string;
  label: string;
  actions: { value: string; label: string }[];
}

/** 动作下拉：按类别分组；关键词同时匹配中文名和 code（不区分大小写） */
export function actionGroups(
  category: string | undefined,
  keyword: string,
  i18n: Translator,
): ActionGroup[] {
  const query = keyword.trim().toLocaleLowerCase();
  const categories = AUDIT_CATEGORIES.filter((item) => !category || item === category);
  return categories
    .map((item) => ({
      category: item,
      label: categoryLabel(item, i18n),
      actions: AUDIT_ACTIONS[item]
        .map((value) => ({ value, label: actionLabel(value, i18n) }))
        .filter(
          (option) =>
            !query ||
            option.label.toLocaleLowerCase().includes(query) ||
            option.value.includes(query),
        ),
    }))
    .filter((group) => group.actions.length > 0);
}
