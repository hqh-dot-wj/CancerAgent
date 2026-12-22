import type { AgentKind, AnyNode, FieldDecl, NodeConfigOf, NodeType, VarType } from './types';

/**
 * 各种节点的出口和输出（agent-v1.md 第 3 节、admin-agent-v1.md 第 4.3 节的表）。后端是
 * app/agent/dsl/nodes/*.py 的 handles、outputs，两边对照共用样例 docs/api/dsl-fixtures/node-specs.json。
 *
 * 纯函数，不经注册表：可用变量（scope.ts）要算图里每种节点的输出，包括还没开放、没登记的类型
 * （样例里就有）。注册表的 outlets()、outputs() 也调这里，M2.2 起开放的节点照此办理。
 */

/** 一项输出：下游引用它写 [节点 id, name]。结束节点的类型同所引用的变量，这里记作 null */
export interface NodeOutput {
  readonly name: string;
  readonly type: VarType | null;
}

export const HANDLE_OUT = 'out';
export const HANDLE_ELSE = 'else';
/** 选了「走失败分支」时多出的出口；出口列表里不含它 */
export const HANDLE_ERROR = 'error';

/** 支持错误策略的节点（后端 supports_error_policy）：只有它们能选「走失败分支」 */
export const ERROR_POLICY_TYPES: ReadonlySet<NodeType> = new Set<NodeType>([
  'agent',
  'llm',
  'knowledge_retrieval',
  'question_classifier',
  'parameter_extractor',
]);

type Outputs<T extends NodeType> = (config: NodeConfigOf<T>, kind: AgentKind) => NodeOutput[];
type Handles<T extends NodeType> = (config: NodeConfigOf<T>) => string[];

const none = (): NodeOutput[] => [];
const outOnly = (): string[] => [HANDLE_OUT];

/** 字段声明对应的输出；名字还空着的不算 */
export function declaredOutputs(fields: readonly FieldDecl[] | undefined): NodeOutput[] {
  return (fields ?? []).filter((item) => item.name).map(({ name, type }) => ({ name, type }));
}

/** 对话型固定有 query、files，再加声明的输入；任务型只有声明的输入 */
export function startOutputs(config: NodeConfigOf<'start'>, kind: AgentKind): NodeOutput[] {
  const inputs = declaredOutputs(config.inputs);
  if (kind !== 'chat') {
    return inputs;
  }
  return [{ name: 'query', type: 'string' }, { name: 'files', type: 'array[file]' }, ...inputs];
}

/** 名字还空着的不算；类型同所引用的变量，记作 null */
export function endOutputs(config: NodeConfigOf<'end'>): NodeOutput[] {
  return (config.outputs ?? [])
    .filter((item) => item.name)
    .map(({ name }) => ({ name, type: null }));
}

const OUTPUTS: { [T in NodeType]: Outputs<T> } = {
  start: startOutputs,
  agent: () => [
    { name: 'text', type: 'string' },
    { name: 'citations', type: 'array[object]' },
  ],
  // text 是模型的原始输出；kind = json 时再加每个字段一个同名输出
  llm: (config) => {
    const format = config.response_format;
    const fields = format?.kind === 'json' ? declaredOutputs(format.fields) : [];
    return [{ name: 'text', type: 'string' }, ...fields];
  },
  knowledge_retrieval: () => [{ name: 'result', type: 'array[object]' }],
  if_else: none,
  question_classifier: () => [
    { name: 'class_id', type: 'string' },
    { name: 'class_name', type: 'string' },
  ],
  parameter_extractor: (config) => [
    ...declaredOutputs(config.parameters),
    { name: 'missing', type: 'array[string]' },
  ],
  template: () => [{ name: 'output', type: 'string' }],
  variable_assigner: none,
  answer: none,
  end: endOutputs,
};

const HANDLES: { [T in NodeType]: Handles<T> } = {
  start: outOnly,
  agent: outOnly,
  llm: outOnly,
  knowledge_retrieval: outOnly,
  if_else: (config) => [...(config.cases ?? []).map((item) => item.id), HANDLE_ELSE],
  question_classifier: (config) => (config.classes ?? []).map((item) => item.id),
  parameter_extractor: outOnly,
  template: outOnly,
  variable_assigner: outOnly,
  answer: outOnly,
  end: () => [],
};

/** 某种节点在这份配置下的输出 */
export function outputsOf<T extends NodeType>(
  type: T,
  config: NodeConfigOf<T>,
  kind: AgentKind,
): NodeOutput[] {
  return OUTPUTS[type](config, kind);
}

/** 某种节点在这份配置下的出口 id，按显示顺序；不含失败分支的 error */
export function handlesOf<T extends NodeType>(type: T, config: NodeConfigOf<T>): string[] {
  return HANDLES[type](config);
}

/** 草稿里的节点的出口：缺了 config 时按空配置算；不认识的类型（以后的版本建的）为 null */
export function nodeHandles(node: AnyNode): string[] | null {
  return Object.hasOwn(HANDLES, node.type) ? handlesOf(node.type, node.config ?? {}) : null;
}

/** 草稿里的节点：缺了 config 时按空配置算（同后端的默认值）；不认识的类型（以后的版本建的）没有输出 */
export function nodeOutputs(node: AnyNode, kind: AgentKind): NodeOutput[] {
  return Object.hasOwn(OUTPUTS, node.type) ? outputsOf(node.type, node.config ?? {}, kind) : [];
}
