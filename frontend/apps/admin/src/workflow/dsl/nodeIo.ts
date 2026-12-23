import type {
  AgentKind,
  AnyNode,
  FieldDecl,
  NodeConfigOf,
  NodeType,
  RefPath,
  VarType,
} from './types';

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
/** 人工输入超时走的出口，排在各按钮之后 */
export const HANDLE_TIMEOUT = 'timeout';
/** 迭代、循环连向内部第一个节点的出口 */
export const HANDLE_BODY = 'body';
/** 迭代、循环都给内部节点的容器变量：第几项或第几轮，从 0 起 */
export const CONTAINER_INDEX = 'index';
/** 容器（agent-v1.md 第 3.4 节）：内部节点的 parent_id 指向它 */
export const CONTAINER_TYPES: ReadonlySet<NodeType> = new Set<NodeType>(['iteration', 'loop']);
/** 聚合节点默认的一组（同后端 AggregatorConfig 的默认值） */
export const DEFAULT_AGGREGATOR_GROUP = 'output';
/** 工具节点固定的两个输出；output_fields 里和它们重名的不算 */
const TOOL_BASE_OUTPUTS: readonly NodeOutput[] = [
  { name: 'text', type: 'string' },
  { name: 'json', type: 'object' },
];
const TOOL_RESERVED: ReadonlySet<string> = new Set(TOOL_BASE_OUTPUTS.map((item) => item.name));
/** 能带技能的运行框架（store-v1.md 10.3）：比 agent-loop/1 多一个 files 输出，有没有选技能都一样 */
export const SKILL_HARNESS = 'agent-loop/2';
/** 工作区 outputs/ 下的产出文件：agent-loop/2 的智能体节点、技能节点都有 */
const FILES_OUTPUT: NodeOutput = { name: 'files', type: 'array[file]' };

/** 支持错误策略的节点（后端 supports_error_policy）：只有它们能选「走失败分支」 */
export const ERROR_POLICY_TYPES: ReadonlySet<NodeType> = new Set<NodeType>([
  'agent',
  'llm',
  'knowledge_retrieval',
  'question_classifier',
  'parameter_extractor',
  'tool',
  'http_request',
  'subflow',
  'code',
  'skill',
]);

type Outputs<T extends NodeType> = (config: NodeConfigOf<T>, kind: AgentKind) => NodeOutput[];
type Handles<T extends NodeType> = (config: NodeConfigOf<T>) => string[];

const none = (): NodeOutput[] => [];
const outOnly = (): string[] => [HANDLE_OUT];
const bodyAndOut = (): string[] => [HANDLE_BODY, HANDLE_OUT];

type AggregatorGroup = NonNullable<NodeConfigOf<'aggregator'>['groups']>[number];

/** 缺了 groups 时同后端的默认值：一组 output，取第一个有值的 */
function aggregatorGroups(
  config: Pick<NodeConfigOf<'aggregator'>, 'groups'>,
): readonly AggregatorGroup[] {
  return config.groups ?? [{ name: DEFAULT_AGGREGATOR_GROUP, mode: 'first', refs: [] }];
}

// 生成类型里带默认值的字段是必填的（max_iterations），草稿里缺了 config 时只看 variables
function loopVariables(config: Pick<NodeConfigOf<'loop'>, 'variables'>): NodeOutput[] {
  return (config.variables ?? [])
    .filter((item) => item.name)
    .map(({ name, type }) => ({ name, type: type ?? 'string' }));
}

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
  agent: (config) => [
    { name: 'text', type: 'string' },
    { name: 'citations', type: 'array[object]' },
    ...(config.harness === SKILL_HARNESS ? [FILES_OUTPUT] : []),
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
  // output_fields 由画布按操作的输出结构算出（共用样例 tool-output-fields.json）
  tool: (config) => [
    ...TOOL_BASE_OUTPUTS,
    ...(config.output_fields ?? [])
      .filter((item) => item.name && !TOOL_RESERVED.has(item.name))
      .map(({ name, type }) => ({ name, type })),
  ],
  // 每个字段一个同名输出（名字还空着的不算），再加 action：点的按钮 id，超时为 timeout
  human_input: (config) => [
    ...(config.fields ?? []).filter((item) => item.name).map(({ name, type }) => ({ name, type })),
    { name: 'action', type: 'string' },
  ],
  http_request: () => [
    { name: 'status_code', type: 'number' },
    { name: 'headers', type: 'object' },
    { name: 'body', type: 'string' },
    { name: 'json', type: 'object' },
  ],
  // 类型跟着被收集的输出走，记作 null；推导见 derivedOutputs
  iteration: () => [{ name: 'output', type: null }],
  loop: (config) => [...loopVariables(config), { name: 'iterations', type: 'number' }],
  aggregator: (config) =>
    aggregatorGroups(config)
      .filter((group) => group.name)
      .map(({ name }) => ({ name, type: null })),
  // output_fields 由面板按目标的 io-schema 填
  subflow: (config) =>
    (config.output_fields ?? [])
      .filter((item) => item.name)
      .map(({ name, type }) => ({ name, type })),
  // 声明的输出（M3，executor-v1.md 9.1），名字还空着的不算；类型缺了时同后端的默认值 string
  code: (config) =>
    (config.outputs ?? [])
      .filter((item) => item.name)
      .map(({ name, type }) => ({ name, type: type ?? 'string' })),
  // 设了结构化输出时，声明的字段合成一个对象放进 data（M4，store-v1.md 11.1）
  skill: (config) => [
    { name: 'text', type: 'string' },
    FILES_OUTPUT,
    ...(config.output_schema ? [{ name: 'data', type: 'object' } as const] : []),
  ],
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
  tool: outOnly,
  human_input: (config) => [...(config.actions ?? []).map((item) => item.id), HANDLE_TIMEOUT],
  http_request: outOnly,
  iteration: bodyAndOut,
  loop: bodyAndOut,
  aggregator: outOnly,
  subflow: outOnly,
  code: outOnly,
  skill: outOnly,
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

// ---------------------------------------------------------------- 推导类型（agent-v1.md 第 28.1 节）

/** 推导类型时查一个引用的类型；推不出来为 null */
export type TypeOf = (ref: RefPath) => VarType | null;

/** 配置里的一处引用：path 是节点内的 JSON Pointer */
export interface RefSite {
  readonly path: string;
  readonly ref: RefPath;
}

const ARRAY_OF: Partial<Record<VarType, VarType>> = {
  string: 'array[string]',
  number: 'array[number]',
  boolean: 'array[boolean]',
  object: 'array[object]',
  file: 'array[file]',
};
const ELEMENT_OF: Partial<Record<VarType, VarType>> = Object.fromEntries(
  Object.entries(ARRAY_OF).map(([element, array]) => [array, element]),
);

/** 元素类型对应的数组类型；数组不能再套数组，这时为 null */
export function arrayOf(type: VarType): VarType | null {
  return ARRAY_OF[type] ?? null;
}

/** 数组类型的元素类型；不是数组时为 null */
export function elementOf(type: VarType): VarType | null {
  return ELEMENT_OF[type] ?? null;
}

function typeOfRef(ref: { ref: RefPath } | null | undefined, typeOf: TypeOf): VarType | null {
  return ref ? typeOf(ref.ref) : null;
}

/** 聚合的一组：first 同第一个引用的类型，all 是它的数组；all 收集的是数组时推不出来 */
export function groupType(group: AggregatorGroup, typeOf: TypeOf): VarType | null {
  const first = typeOfRef(group.refs?.[0], typeOf);
  if (first === null || (group.mode ?? 'first') === 'first') {
    return first;
  }
  return arrayOf(first);
}

/**
 * 输出类型跟着引用走的节点（结束、迭代、聚合）按 typeOf 算出的输出，对应后端规格的 derived_outputs；
 * 别的节点为 null，输出照 nodeOutputs。
 */
export function derivedOutputs(node: AnyNode, typeOf: TypeOf): NodeOutput[] | null {
  switch (node.type) {
    case 'end':
      return (node.config?.outputs ?? [])
        .filter((item) => item.name)
        .map((item) => ({ name: item.name ?? '', type: typeOfRef(item.value, typeOf) }));
    case 'iteration': {
      const collected = typeOfRef(node.config?.output, typeOf);
      return [{ name: 'output', type: collected === null ? null : arrayOf(collected) }];
    }
    case 'aggregator':
      return aggregatorGroups(node.config ?? {})
        .filter((group) => group.name)
        .map((group) => ({ name: group.name ?? '', type: groupType(group, typeOf) }));
    default:
      return null;
  }
}

/** 容器给内部节点的变量，对应后端规格的 container_variables；不是容器为 null */
export function containerVariables(node: AnyNode, typeOf: TypeOf): NodeOutput[] | null {
  if (node.type === 'iteration') {
    const items = typeOfRef(node.config?.items, typeOf);
    return [
      { name: 'item', type: items === null ? null : elementOf(items) },
      { name: CONTAINER_INDEX, type: 'number' },
    ];
  }
  if (node.type === 'loop') {
    return [{ name: CONTAINER_INDEX, type: 'number' }, ...loopVariables(node.config ?? {})];
  }
  return null;
}

/**
 * 每轮跑完时在容器里取值的引用，对应后端规格的 body_ref_sites：迭代的 output，
 * 循环的 updates[].value（在前）和 break_condition（在后）。不是容器为空。
 */
export function bodyRefSites(node: AnyNode): RefSite[] {
  if (node.type === 'iteration') {
    const output = node.config?.output;
    return output ? [{ path: '/config/output', ref: output.ref }] : [];
  }
  if (node.type !== 'loop') {
    return [];
  }
  const sites: RefSite[] = [];
  (node.config?.updates ?? []).forEach((item, index) => {
    if (item.value) {
      sites.push({ path: `/config/updates/${index}/value`, ref: item.value.ref });
    }
  });
  (node.config?.break_condition?.items ?? []).forEach((item, index) => {
    const base = `/config/break_condition/items/${index}`;
    if (item.left) {
      sites.push({ path: `${base}/left`, ref: item.left.ref });
    }
    if (item.right && 'ref' in item.right) {
      sites.push({ path: `${base}/right`, ref: item.right.ref });
    }
  });
  return sites;
}
