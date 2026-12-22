import type { BindingOperationOut, ToolBindingOut } from '@/api/toolBindings';
import type { NodeConfigOf, ValueOrRef, VarType } from '../../dsl/types';
import { isSchemaObject, outputFieldsOf, varTypeOf } from './outputFields';

/**
 * 工具节点面板的规则（admin-agent-v1.md 第 4.4、17 节，后端 app/agent/dsl/nodes/tool.py）：
 * - 参数按操作的 input_schema 顶层属性逐个生成，required 里的标星；配置里有、结构里没有的（旧定义留下的）
 *   列在最后，只能删；
 * - 换绑定时操作、参数、超时、输出一起清空；换操作时参数、超时清空，输出按新操作的 output_schema 重算；
 * - 超时不超过操作声明的上限，也不超过 DSL 的 300000 毫秒；为 null 时用工具的上限。
 * 纯函数，不依赖 Vue。
 */

export type ToolConfig = NodeConfigOf<'tool'>;

/** 同后端 TOOL_TIMEOUT_MIN_MS、TOOL_TIMEOUT_MAX_MS */
export const TOOL_TIMEOUT_MIN_MS = 1000;
export const TOOL_TIMEOUT_MAX_MS = 300000;
export const TOOL_TIMEOUT_STEP_MS = 1000;

export interface ToolArgument {
  readonly name: string;
  /** 按属性的 schema 推（规则同输出字段）；推不出来时为 null，常量按已填的值给控件 */
  readonly type: VarType | null;
  readonly required: boolean;
  /** 属性的 title，没写时为参数名 */
  readonly label: string;
  /** 结构里没有、配置里有：只能删 */
  readonly extra: boolean;
}

function requiredNames(schema: Readonly<Record<string, unknown>>): ReadonlySet<string> {
  const names = Array.isArray(schema.required) ? schema.required : [];
  return new Set(names.filter((name): name is string => typeof name === 'string'));
}

function titleOf(property: unknown): string {
  const title = isSchemaObject(property) ? property.title : undefined;
  return typeof title === 'string' ? title.trim() : '';
}

/** 参数的行：先是结构里的顶层属性（按出现顺序），再是配置里多出来的 */
export function argumentsOf(
  inputSchema: unknown,
  values: Readonly<Record<string, ValueOrRef>> = {},
): ToolArgument[] {
  const schema = isSchemaObject(inputSchema) ? inputSchema : {};
  const properties = isSchemaObject(schema.properties) ? schema.properties : {};
  const required = requiredNames(schema);
  const declared = Object.entries(properties).map(([name, property]) => ({
    name,
    type: varTypeOf(property),
    required: required.has(name),
    label: titleOf(property) || name,
    extra: false,
  }));
  const extras = Object.keys(values)
    .filter((name) => !Object.hasOwn(properties, name))
    .map((name) => ({ name, type: null, required: false, label: name, extra: true }));
  return [...declared, ...extras];
}

/** 超时的上限：操作声明的上限，不超过 DSL 的上限 */
export function timeoutMax(operation: Pick<BindingOperationOut, 'timeout_ms'> | undefined): number {
  const declared = operation?.timeout_ms ?? TOOL_TIMEOUT_MAX_MS;
  return Math.max(TOOL_TIMEOUT_MIN_MS, Math.min(declared, TOOL_TIMEOUT_MAX_MS));
}

/** 换绑定：操作、参数、超时、输出一起清空 */
export function withBinding(config: ToolConfig, bindingId: string): ToolConfig {
  return {
    ...config,
    binding_id: bindingId,
    operation: '',
    arguments: {},
    timeout_ms: null,
    output_fields: [],
  };
}

/** 换操作：参数、超时清空，输出按新操作的输出结构算 */
export function withOperation(
  config: ToolConfig,
  operation: Pick<BindingOperationOut, 'operation' | 'output_schema'>,
): ToolConfig {
  return {
    ...config,
    operation: operation.operation,
    arguments: {},
    timeout_ms: null,
    output_fields: outputFieldsOf(operation.output_schema),
  };
}

export function operationOf(
  binding: ToolBindingOut | undefined,
  name: string | null | undefined,
): BindingOperationOut | undefined {
  return name ? binding?.operations.find((item) => item.operation === name) : undefined;
}

/** 绑定的显示名：工具名；同一个工具绑了几次时带上别名，好区分 */
export function bindingLabel(binding: ToolBindingOut, all: readonly ToolBindingOut[]): string {
  const twins = all.filter((item) => item.tool.id === binding.tool.id).length;
  return twins > 1 ? `${binding.tool.name} / ${binding.alias}` : binding.tool.name;
}

/** 操作的显示名：标题，没写时为操作名 */
export function operationLabel(
  operation: Pick<BindingOperationOut, 'title' | 'operation'>,
): string {
  return operation.title.trim() || operation.operation;
}
