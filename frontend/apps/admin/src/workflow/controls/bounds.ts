import type { GraphLimits } from '../dsl/types';
import type { Milestone } from '../nodes/spec';

/**
 * 控件的取值范围，由 min、max、multiple-limit、maxlength 表达，不写成说明文字。
 * 上限同 OpenAPI 里 DSL schema 的 maximum、maxItems（后端 app/agent/dsl，bounds.test.ts 对照 docs/api/openapi.json），
 * 下限 schema 里没有，同后端发布校验（app/agent/validation/values.py）。
 * 数字框统一听 change（失焦、回车、点上下箭头时）再发操作：ElInputNumber 打字时就发 update:modelValue，
 * 提交时还会再发一次。
 */

/** 模板原文的长度上限（agent-v1.md 2.6），由编辑器的事务过滤拦下 */
export const TEMPLATE_MAX_LENGTH = 20000;

export const FALLBACK_MODELS_MAX = 3;
export const KB_IDS_MAX = 10;
export const HISTORY_TURNS_MAX = 20;
export const NO_HIT_TEXT_MAX_LENGTH = 2000;
/** 字段声明最多几个：开始节点的输入、大模型的 JSON 字段等都是 20 */
export const FIELD_DECL_MAX = 20;
/** 结束节点的输出最多几项 */
export const END_OUTPUTS_MAX = 20;

const TEMPERATURE_MAX = 2;
const TEMPERATURE_STEP = 0.1;
const TOP_P_STEP = 0.05;
const PARAM_PRECISION = 2;

export interface NumberBound {
  min: number;
  max: number;
  step: number;
  precision: number;
}

export const TEMPERATURE: NumberBound = {
  min: 0,
  max: TEMPERATURE_MAX,
  step: TEMPERATURE_STEP,
  precision: PARAM_PRECISION,
};

export const TOP_P: NumberBound = { min: 0, max: 1, step: TOP_P_STEP, precision: PARAM_PRECISION };

export const REASONING_EFFORTS = ['low', 'medium', 'high'] as const;

// ---------------------------------------------------------------- 智能体节点的 limits

export type AgentLimitKey = 'max_steps' | 'max_tool_calls' | 'max_output_tokens';

export interface AgentLimitSpec {
  key: AgentLimitKey;
  /** 字段名的文案键 agentNodes.fields.<label> */
  label: string;
  min: number;
  max: number;
  /** 清空时回到的值：后端的默认值 */
  fallback: number;
  step: number;
  /** 从哪个里程碑起出现：工具调用次数要等 M2.3 有了工具 */
  milestone: Milestone;
}

const MAX_STEPS_MAX = 20;
const MAX_STEPS_DEFAULT = 8;
const MAX_TOOL_CALLS_MAX = 50;
const MAX_TOOL_CALLS_DEFAULT = 10;
const OUTPUT_TOKENS_MAX = 32000;
const OUTPUT_TOKENS_DEFAULT = 2000;
const OUTPUT_TOKENS_STEP = 100;

/** 一个必填的整数：清空时回到 fallback（后端的默认值） */
export interface RequiredIntBound {
  min: number;
  max: number;
  step: number;
  fallback: number;
}

/** 最大输出 token：大模型节点的 max_output_tokens、智能体节点的 limits.max_output_tokens 同一范围 */
export const OUTPUT_TOKENS: RequiredIntBound = {
  min: 1,
  max: OUTPUT_TOKENS_MAX,
  step: OUTPUT_TOKENS_STEP,
  fallback: OUTPUT_TOKENS_DEFAULT,
};

export const AGENT_LIMIT_SPECS: readonly AgentLimitSpec[] = [
  {
    key: 'max_steps',
    label: 'maxSteps',
    min: 1,
    max: MAX_STEPS_MAX,
    fallback: MAX_STEPS_DEFAULT,
    step: 1,
    milestone: 'M2.1',
  },
  {
    key: 'max_tool_calls',
    label: 'maxToolCalls',
    min: 0,
    max: MAX_TOOL_CALLS_MAX,
    fallback: MAX_TOOL_CALLS_DEFAULT,
    step: 1,
    milestone: 'M2.3',
  },
  { key: 'max_output_tokens', label: 'maxOutputTokens', ...OUTPUT_TOKENS, milestone: 'M2.1' },
];

/** 各项的默认值，写进节点的默认配置 */
export function limitDefaults(specs: readonly AgentLimitSpec[]): Record<AgentLimitKey, number> {
  // 每份 specs 都是三项齐全的
  return Object.fromEntries(specs.map(({ key, fallback }) => [key, fallback])) as Record<
    AgentLimitKey,
    number
  >;
}

// ---------------------------------------------------------------- 技能节点（M4.3，store-v1.md 11.1）

export const SKILL_INSTRUCTION_MAX_LENGTH = 8000;
const SKILL_TOOL_CALLS_DEFAULT = 20;

/** 技能节点的 limits：范围同智能体节点；读说明、读文件、跑脚本都算工具调用，默认多一些 */
export const SKILL_LIMIT_SPECS: readonly AgentLimitSpec[] = AGENT_LIMIT_SPECS.map((spec) =>
  spec.key === 'max_tool_calls' ? { ...spec, fallback: SKILL_TOOL_CALLS_DEFAULT } : spec,
);

// ---------------------------------------------------------------- 图上的 limits

export type RunLimitKey = keyof GraphLimits;

export interface RunLimitSpec {
  key: RunLimitKey;
  label: string;
  step: number;
}

const TIMEOUT_STEP = 10;
const RUN_TOKENS_STEP = 1000;

/** 下限都是 1，上限和平台默认值按智能体的类型由草稿接口的 limit_bounds 给 */
export const RUN_LIMIT_MIN = 1;

export const RUN_LIMIT_SPECS: readonly RunLimitSpec[] = [
  { key: 'max_node_executions', label: 'maxNodeExecutions', step: 1 },
  { key: 'timeout_seconds', label: 'timeoutSeconds', step: TIMEOUT_STEP },
  { key: 'max_run_tokens', label: 'maxRunTokens', step: RUN_TOKENS_STEP },
];
