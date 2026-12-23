import type { ToolBindingOut } from '@/api/toolBindings';
import {
  type BindingListRow,
  bindingRows,
  type BindingTool,
  isSkill,
  TOOL_BINDING_IDS_MAX,
} from './bindingForm';

/**
 * 智能体的绑定在界面上分两类（store-v1.md 12.3）：工具（MCP、函数工具）和技能。智能体节点的「工具」「技能」
 * 两组共用一份列表和弹窗，差别都在这里：写回哪个字段、最多几个、弹窗里能选哪几类、不一样的文案。
 * 纯函数，不依赖 Vue。
 */
export type BindingKind = 'tool' | 'skill';

/** 智能体节点最多选几个技能，同 AgentConfig.skill_binding_ids 的 maxItems */
export const SKILL_BINDING_IDS_MAX = 5;

interface KindSpec {
  /** 智能体节点里放这一类的字段；单个绑定的问题在后面接下标 */
  readonly path: string;
  readonly max: number;
  /** 弹窗里能选的工具类型 */
  readonly types: readonly BindingTool['type'][];
}

export const BINDING_KINDS: Readonly<Record<BindingKind, KindSpec>> = {
  tool: {
    path: '/config/tool_binding_ids',
    max: TOOL_BINDING_IDS_MAX,
    types: ['mcp', 'function'],
  },
  skill: { path: '/config/skill_binding_ids', max: SKILL_BINDING_IDS_MAX, types: ['skill'] },
};

/** 两类不一样的文案的键 */
export const KIND_TEXTS = {
  tool: {
    add: 'agentTools.bindings.add',
    empty: 'agentTools.bindings.empty',
    addTitle: 'agentTools.dialog.addTitle',
    editTitle: 'agentTools.dialog.editTitle',
    name: 'agentTools.dialog.tool',
    noTools: 'agentTools.dialog.noTools',
  },
  skill: {
    add: 'agentTools.skills.add',
    empty: 'agentTools.skills.empty',
    addTitle: 'agentTools.skills.addTitle',
    editTitle: 'agentTools.skills.editTitle',
    name: 'agentTools.skills.name',
    noTools: 'agentTools.skills.noTools',
  },
} as const satisfies Record<BindingKind, Record<string, string>>;

export function isOfKind(binding: ToolBindingOut, kind: BindingKind): boolean {
  return isSkill(binding.tool) === (kind === 'skill');
}

/**
 * 一组的行：这一类的绑定；勾进了这一组、但不是这一类的（手写的图）也各占一行，好取消勾选、对上问题。
 */
export function kindRows(
  loaded: readonly ToolBindingOut[],
  selected: readonly string[],
  kind: BindingKind,
  ready: boolean,
): BindingListRow[] {
  const picked = new Set(selected);
  const listed = loaded.filter((item) => isOfKind(item, kind) || picked.has(item.id));
  return bindingRows(listed, selected, ready);
}
