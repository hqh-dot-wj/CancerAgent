/**
 * 节点注册表的登记项（docs/design/admin-agent-v1.md 第 4.3 节）。
 * 每种节点一个目录 nodes/<type>/：index.ts 用 registry.ts 的 registerNode 登记，另有卡片、面板两个组件。
 * 加一种节点只加目录，不改画布核心。
 * 文案键：类型名 agentNodes.types.<type>，悬停说明 agentNodes.hints.<type>，出口名 agentNodes.outlets.<id>。
 */
import type { Component } from 'vue';
import type { AgentKind, NodeConfigOf, NodeType, VarType } from '../dsl/types';

/** 按先后排；前端开放节点的里程碑 */
export const MILESTONES = ['M2.1', 'M2.2', 'M2.3', 'M2.4'] as const;
export type Milestone = (typeof MILESTONES)[number];

/** 一个出口 */
export interface OutletSpec {
  /** 出口 id，即连线的 source_handle：out、else、各条件或类别的 id、各按钮的 id…… */
  id: string;
  /** 显示名：配置里带的名字（类别名、按钮名）；不给时用文案 agentNodes.outlets.<id> */
  label?: string;
}

/** 一项输出：下游引用它写 [节点 id, name]。结束节点的类型同所引用的变量，记作 null（同后端 NODE_SPECS） */
export interface OutputDecl {
  name: string;
  type: VarType | null;
}

/**
 * 算默认配置、输出时的上下文：画布类型，以及图以外的数据。
 * 外部数据的缓存随里程碑加字段：M2.3 工具操作的输入输出结构，M2.4 子流程的输入输出；M2.1 的节点用不到。
 */
export interface NodeContext {
  kind: AgentKind;
}

export interface NodeSpec<T extends NodeType = NodeType> {
  type: T;
  /** 当前里程碑（registry.ts 的 CURRENT_MILESTONE）还没到的不进节点库 */
  milestone: Milestone;
  /** @element-plus/icons-vue 的图标 */
  icon: Component;
  /** 新建时的 id 前缀，后接序号（llm_1）；开始、结束的 id 固定为 start、end */
  idPrefix: string;
  /** 能用在哪种类型的智能体里 */
  kinds: readonly AgentKind[];
  /** 整张图只能有一个（开始、结束） */
  singleton?: boolean;
  /** 容器节点（迭代、循环） */
  container?: boolean;
  /** 能不能放进容器 */
  allowInContainer: boolean;
  /** 支持错误策略：面板末尾多一组「出错时」（M2.4） */
  supportsErrorPolicy: boolean;
  defaultConfig(ctx: NodeContext): NodeConfigOf<T>;
  /** 出口，按显示顺序。选了「走失败分支」时多出的 error 出口不在这里，画布按 error_policy 加 */
  outlets(config: NodeConfigOf<T>): OutletSpec[];
  /** 输出名和类型：变量选择器按它列候选 */
  outputs(config: NodeConfigOf<T>, ctx: NodeContext): OutputDecl[];
  /** 画布卡片的正文 */
  card: Component;
  /** 配置面板的正文 */
  panel: Component;
}

/** 任意一种节点的登记项：按 type 收窄后，config 的类型跟着对上 */
export type AnyNodeSpec = { [T in NodeType]: NodeSpec<T> }[NodeType];

/**
 * 登记项要单独导出（如给测试用）时用它写：按 type 推断 config 的类型。
 * @example export const answerSpec = defineNodeSpec({ type: 'answer', … }); registerNode(answerSpec);
 */
export function defineNodeSpec<T extends NodeType>(spec: NodeSpec<T>): NodeSpec<T> {
  return spec;
}
