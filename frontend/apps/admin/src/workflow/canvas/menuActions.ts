import type { AnyNodeSpec } from '../nodes/spec';

/**
 * 节点的右键菜单有哪几项（admin-agent-v1.md 第 4.4 节、第 15 节的运行桥）：
 * - 试跑、从这里运行：有运行的桥、桥说能点（canTest、canRunFrom）时才有；开始节点不试跑；
 * - 复制：能编辑；整张图只能有一个的（开始、结束）、容器（要连内部一起复制，M2.4）不复制；
 * - 删除：能编辑；开始节点不能删。
 * 没登记的类型只能删。配置面板头的「试跑」「从这里运行」也按这里的规则。
 */

export type NodeMenuAction = 'test' | 'runFrom' | 'duplicate' | 'delete';

export interface RunAbility {
  readonly canTest: boolean;
  readonly canRunFrom: boolean;
}

export interface MenuInput {
  readonly type: string;
  readonly spec: AnyNodeSpec | undefined;
  readonly editable: boolean;
  /** 没有运行的桥（只读查看历史版本）时为 null */
  readonly run: RunAbility | null;
}

const START_TYPE = 'start';

/** 能不能试跑、从这里运行 */
export function runActions(input: MenuInput): NodeMenuAction[] {
  if (!input.run || !input.spec) {
    return [];
  }
  const actions: NodeMenuAction[] = [];
  if (input.run.canTest && input.type !== START_TYPE) {
    actions.push('test');
  }
  if (input.run.canRunFrom) {
    actions.push('runFrom');
  }
  return actions;
}

function editActions(input: MenuInput): NodeMenuAction[] {
  if (!input.editable) {
    return [];
  }
  const copyable = input.spec !== undefined && !input.spec.singleton && !input.spec.container;
  const actions: NodeMenuAction[] = copyable ? ['duplicate'] : [];
  if (input.type !== START_TYPE) {
    actions.push('delete');
  }
  return actions;
}

export function nodeMenuActions(input: MenuInput): NodeMenuAction[] {
  return [...runActions(input), ...editActions(input)];
}
