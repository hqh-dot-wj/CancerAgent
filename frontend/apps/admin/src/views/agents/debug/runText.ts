import { EMPTY_VALUE } from '@agent-platform/shared';
import { computed, type MaybeRefOrGetter, toValue } from 'vue';
import { useI18n } from 'vue-i18n';
import type { AnyNode, Graph } from '@/workflow/dsl/types';

/** 运行读数、错误、节点名的文字（admin-agent-v1.md 第 5.3、5.5、9 节），在组件 setup 里调用 */

const SECOND_MS = 1000;
const MINUTE_S = 60;
// 调试的单次花费常常不到一分钱，保留到 4 位小数
const COST_DIGITS = 4;

/** 运行或步骤的错误：code 是运行错误码（步骤上的是字符串） */
export interface RunErrorLike {
  readonly code: string;
  readonly message: string;
}

export function useRunText() {
  const { t, te, locale } = useI18n();
  const counts = computed(() => new Intl.NumberFormat(locale.value, { maximumFractionDigits: 0 }));
  const costs = computed(
    () => new Intl.NumberFormat(locale.value, { maximumFractionDigits: COST_DIGITS }),
  );

  /** 「320 ms」「3.2 秒」「2 分 5 秒」；没有值时为占位符 */
  function duration(ms: number | null | undefined): string {
    if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) {
      return EMPTY_VALUE;
    }
    if (ms < SECOND_MS) {
      return t('agentRuns.duration.ms', { n: Math.round(ms) });
    }
    const seconds = ms / SECOND_MS;
    if (seconds < MINUTE_S) {
      return t('agentRuns.duration.seconds', { n: Number(seconds.toFixed(1)) });
    }
    const whole = Math.round(seconds);
    return t('agentRuns.duration.minutes', {
      m: Math.floor(whole / MINUTE_S),
      s: whole % MINUTE_S,
    });
  }

  /** 千分位：1,024 */
  function count(value: number | null | undefined): string {
    return typeof value === 'number' ? counts.value.format(value) : EMPTY_VALUE;
  }

  /** 元，不带单位：0.012 */
  function cost(value: number | null | undefined): string {
    return typeof value === 'number' ? costs.value.format(value) : EMPTY_VALUE;
  }

  /** 有 agentRuns.errorCodes.<CODE> 时用它，没有时用后端的 message */
  function errorText(error: RunErrorLike | null | undefined): string {
    if (!error) {
      return '';
    }
    const key = `agentRuns.errorCodes.${error.code}`;
    return te(key) ? t(key) : error.message;
  }

  return { duration, count, cost, errorText };
}

/**
 * 节点的显示名：草稿里这个节点的 title；为空、或节点已不在草稿里时用类型名 agentNodes.types.<type>，
 * 类型名也没有时用节点 id。
 */
export function useNodeName(graph: MaybeRefOrGetter<Graph | null | undefined>) {
  const { t, te } = useI18n();
  const nodes = computed(
    () => new Map<string, AnyNode>((toValue(graph)?.nodes ?? []).map((node) => [node.id, node])),
  );

  return (nodeId: string | null | undefined, type?: string | null): string => {
    if (!nodeId) {
      return EMPTY_VALUE;
    }
    const node = nodes.value.get(nodeId);
    if (node?.title) {
      return node.title;
    }
    const key = `agentNodes.types.${type ?? node?.type ?? ''}`;
    return te(key) ? t(key) : nodeId;
  };
}

/** 运行的方式：「完整」「单节点「大模型」」「从「大模型」开始」（admin-agent-v1.md 第 5.8 节） */
export function useModeText(graph: MaybeRefOrGetter<Graph | null | undefined>) {
  const { t } = useI18n();
  const nodeName = useNodeName(graph);

  return (mode: string | null | undefined, nodeId: string | null | undefined): string =>
    mode ? t(`agentRuns.history.modes.${mode}`, { name: nodeName(nodeId) }) : '';
}
