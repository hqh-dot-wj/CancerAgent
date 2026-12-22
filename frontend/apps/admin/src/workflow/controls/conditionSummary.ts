import { type MaybeRefOrGetter, toValue } from 'vue';
import { useI18n } from 'vue-i18n';
import type { CompareOp, Condition, ConditionItem, Graph, Ref, ValueOrRef } from '../dsl/types';
import { isRef } from '../dsl/types';
import { type ConditionLogic, hasRight } from './conditionRules';
import { operatorLabelKey, useNodeNames } from './labels';

/**
 * 条件的一句话摘要（画布卡片上一个分支一行，admin-agent-v1.md 第 4.4 节）：
 * 「问题分类 / class_id 等于 refund 且 开始 / vip 为真」。变量写成「节点名 / 变量名」，同模板的占位符；
 * 没选左边或运算符的比较不算，没填的右边不写。
 */

export interface SummaryText {
  variable(ref: Ref): string;
  op(op: CompareOp): string;
  logic(logic: ConditionLogic): string;
  bool(value: boolean): string;
  listSeparator(): string;
}

function constText(value: unknown, text: SummaryText): string {
  if (Array.isArray(value)) {
    return value.map((item) => constText(item, text)).join(text.listSeparator());
  }
  if (typeof value === 'boolean') {
    return text.bool(value);
  }
  if (value === null || value === undefined) {
    return '';
  }
  return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

function rightText(right: ValueOrRef | null | undefined, text: SummaryText): string {
  if (!right) {
    return '';
  }
  return isRef(right) ? text.variable(right) : constText(right.value, text);
}

/** 一行比较的摘要；没选左边或运算符时为空串 */
export function itemSummary(item: ConditionItem, text: SummaryText): string {
  if (!item.left || !item.op) {
    return '';
  }
  const right = hasRight(item.op) ? rightText(item.right, text) : '';
  return [text.variable(item.left), text.op(item.op), right].filter(Boolean).join(' ');
}

export function conditionSummary(
  condition: Condition | null | undefined,
  text: SummaryText,
): string {
  const parts = (condition?.items ?? []).map((item) => itemSummary(item, text)).filter(Boolean);
  return parts.join(` ${text.logic(condition?.logic ?? 'and')} `);
}

/** 摘要用的文案：节点名按 graph 取，运算符取 agentNodes.operators，且 / 或、是 / 否取 agentLogic */
export function useSummaryText(graph: MaybeRefOrGetter<Graph | null>): SummaryText {
  const { t } = useI18n();
  const names = useNodeNames();
  return {
    variable: ({ ref: [namespace, name] }) =>
      `${names.sourceName(toValue(graph), namespace)} / ${name}`,
    op: (op) => t(operatorLabelKey(op)),
    logic: (logic) => t(`agentLogic.logic.${logic}`),
    bool: (value) => t(value ? 'agentLogic.summary.boolTrue' : 'agentLogic.summary.boolFalse'),
    listSeparator: () => t('agentLogic.summary.listSeparator'),
  };
}
