/**
 * 图 DSL 的类型（docs/design/agent-v1.md 第 2–4 节）：全部从 OpenAPI 生成的类型里取，不手写字段。
 * 后端改了 DSL、跑过 make gen-api 后这里跟着变。纯 TS，不依赖 Vue。
 */
import type { components } from '@agent-platform/api-client';

type Schemas = components['schemas'];

// ---------------------------------------------------------------- 图

/** 整张图：nodes、edges、layout、conversation_variables、limits */
export type Graph = Schemas['Graph'];
/** 对话型、任务型：图的 kind 和智能体一致 */
export type AgentKind = Schemas['AgentKind'];
/** 草稿的形状：simple 能用表单编辑，custom 只能用画布 */
export type GraphShape = Schemas['DraftOut']['shape'];
/** 任意一种节点，按 type 区分 */
export type AnyNode = Schemas['AnyNode'];
export type NodeType = Schemas['NodeType'];
/** 连线：没有 id，(source, source_handle, target) 唯一 */
export type Edge = Schemas['Edge'];
/** 节点在画布上的位置；容器节点另有宽高，容器内的坐标相对容器 */
export type NodePosition = Schemas['NodePosition'];
/** 键是节点 id；和执行无关 */
export type GraphLayout = NonNullable<Graph['layout']>;
/** 整次运行的上限，不填的项用平台默认值 */
export type GraphLimits = Schemas['GraphLimits'];
/** 会话变量：只有对话型能声明，跨轮保留 */
export type ConversationVariable = Schemas['ConversationVariable'];

// ---------------------------------------------------------------- 节点

/** 某种节点：NodeOf<'llm'> 是 LlmNode */
export type NodeOf<T extends NodeType> = Extract<AnyNode, { type: T }>;
/** 某种节点的配置：NodeConfigOf<'agent'> 是 AgentConfig（生成类型里 config 可缺省，这里去掉 undefined） */
export type NodeConfigOf<T extends NodeType> = NonNullable<NodeOf<T>['config']>;
/** 各种节点都有的字段：id、title、parent_id、error_policy */
export type NodeCommon = Omit<AnyNode, 'type' | 'config'>;

const NODE_TYPE_FLAGS: Record<NodeType, true> = {
  start: true,
  agent: true,
  llm: true,
  knowledge_retrieval: true,
  if_else: true,
  question_classifier: true,
  parameter_extractor: true,
  template: true,
  variable_assigner: true,
  answer: true,
  end: true,
  tool: true,
  human_input: true,
  http_request: true,
  iteration: true,
  loop: true,
  aggregator: true,
  subflow: true,
  code: true,
  skill: true,
};
/** 生成类型里的全部节点类型（按枚举顺序）；用 Record 写，生成的类型加了取值时这里编译不过 */
export const NODE_TYPES = Object.keys(NODE_TYPE_FLAGS) as NodeType[];

// ---------------------------------------------------------------- 变量与取值

/** 变量类型；类型检查按完全相等，只有模板例外 */
export type VarType = Schemas['VarType'];
/** 变量引用：ref 是 [命名空间或节点 id, 变量名]，如 ['sys', 'query']、['llm_1', 'text'] */
export type Ref = Schemas['Ref'];
export type RefPath = Ref['ref'];
export type JsonValue = Schemas['JsonValue'];
export type ConstValue = Schemas['ConstValue'];
/** 常量或引用 */
export type ValueOrRef = Schemas['ValueOrRef'];
/** 模板原文：占位符 {{#节点 id.输出名#}}，前端不求值 */
export type Template = Schemas['Template'];
/** 字段声明：开始节点的输入、大模型的 JSON 输出、参数提取的参数等 */
export type FieldDecl = Schemas['FieldDecl'];
export type Condition = Schemas['Condition'];
export type ConditionItem = Schemas['ConditionItem'];
export type CompareOp = Schemas['CompareOp'];
export type ErrorPolicy = Schemas['ErrorPolicy'];
export type RetryPolicy = Schemas['RetryPolicy'];
/** 模型选择：model_or_route 是模型 id 或 @路由别名，没选时为 null */
export type ModelSelection = Schemas['ModelSelection'];
export type ModelParams = Schemas['ModelParams'];
/** 引用的一段资料：智能体节点的 citations、retrieval.done 都是它 */
export type Citation = Schemas['Citation'];

/** 取值是引用（另一种是常量） */
export function isRef(value: ValueOrRef | null | undefined): value is Ref {
  return typeof value === 'object' && value !== null && 'ref' in value;
}

// ---------------------------------------------------------------- 校验问题

/** 保存、发布、调试时服务端返回的问题；node_id 为 null 是整张图的问题，path 是节点内的 JSON Pointer */
export type Issue = Schemas['Issue'];
/** 文案在 agentIssues.<CODE> */
export type IssueCode = Schemas['IssueCode'];
export type IssueLevel = Schemas['IssueLevel'];
/** 连线类问题指向的线 */
export type IssueEdge = Schemas['IssueEdge'];
