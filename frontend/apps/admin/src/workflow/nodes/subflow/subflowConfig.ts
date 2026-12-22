import type { AgentIoOut } from '@/api/agents';
import type { NodeConfigOf, ValueOrRef, VarType } from '../../dsl/types';

/**
 * 子流程节点面板的规则（agent-v1.md 第 28.1 节，后端 app/agent/dsl/nodes/subflow.py）：
 * - 输入按目标当前版本的 io-schema 逐个生成：任务型是开始节点的输入（必填的标星），对话型只有 query；
 *   配置里有、目标已经没有的（旧版本留下的）列在最后，只能删；
 * - 输出是 output_fields，选目标、点「刷新」时按 io-schema 的 outputs 写；和目标当前版本对不上时
 *   发布校验报 SUBFLOW_OUTPUTS_CHANGED，就地也先标出来；
 * - 换目标时输入清空，输出按新目标重写；「刷新」只重写输出、去掉目标已经没有的输入，填好的留着。
 * 纯函数，不依赖 Vue。
 */

export type SubflowConfig = NodeConfigOf<'subflow'>;
export type SubflowOutputField = NonNullable<SubflowConfig['output_fields']>[number];

/** 对话型目标唯一的输入（同后端 SUBFLOW_QUERY_INPUT） */
export const CHAT_QUERY_INPUT = 'query';

export interface SubflowInput {
  readonly name: string;
  /** 目标已经没有的旧输入为 null：常量按已填的值给控件 */
  readonly type: VarType | null;
  readonly required: boolean;
  /** 输入的 label，没写时为输入名；对话型的 query 由面板显示成「用户问题」 */
  readonly label: string;
  /** 目标已经没有：只能删 */
  readonly extra: boolean;
}

export function emptySubflowConfig(): SubflowConfig {
  return { agent_id: '', inputs: {}, output_fields: [] };
}

/** 输入的行：先是目标的输入（按声明顺序），再是配置里多出来的；还不知道目标的输入时全按旧输入列 */
export function inputsOf(
  io: Pick<AgentIoOut, 'inputs'> | null,
  values: Readonly<Record<string, ValueOrRef>>,
): SubflowInput[] {
  const declared = (io?.inputs ?? []).map((field) => ({
    name: field.name,
    type: field.type,
    required: field.required,
    label: field.label.trim() || field.name,
    extra: false,
  }));
  const names = new Set(declared.map((field) => field.name));
  const extras = Object.keys(values)
    .filter((name) => !names.has(name))
    .map((name) => ({ name, type: null, required: false, label: name, extra: io !== null }));
  return [...declared, ...extras];
}

export function outputFieldsOf(io: Pick<AgentIoOut, 'outputs'>): SubflowOutputField[] {
  return io.outputs.map((output) => ({ name: output.name, type: output.type }));
}

/** 名字、类型、顺序都一样 */
export function sameOutputFields(
  left: readonly SubflowOutputField[],
  right: readonly SubflowOutputField[],
): boolean {
  return (
    left.length === right.length &&
    left.every((field, i) => field.name === right[i]?.name && field.type === right[i]?.type)
  );
}

/** 换目标：输入清空，输出按新目标写；取不到新目标的输入输出时输出也清空 */
export function withTarget(
  config: SubflowConfig,
  agentId: string,
  io: AgentIoOut | null,
): SubflowConfig {
  return {
    ...config,
    agent_id: agentId,
    inputs: {},
    output_fields: io ? outputFieldsOf(io) : [],
  };
}

/** 「刷新」：输出按目标当前版本重写，去掉目标已经没有的输入 */
export function refreshed(config: SubflowConfig, io: AgentIoOut): SubflowConfig {
  const names = new Set(io.inputs.map((field) => field.name));
  const inputs = Object.fromEntries(
    Object.entries(config.inputs ?? {}).filter(([name]) => names.has(name)),
  );
  return { ...config, inputs, output_fields: outputFieldsOf(io) };
}

/** 两份配置一样（都按 JSON 比）：一样时不发操作 */
export function sameConfig(left: SubflowConfig, right: SubflowConfig): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}
