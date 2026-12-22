import { defaultFits } from '../../controls/fieldDecl';
import { type Graph, isRef, type NodeConfigOf, type NodeOf, type VarType } from '../../dsl/types';
import { nextOutletId } from '../if_else/outletIds';

/**
 * 人工输入节点（agent-v1.md 第 3.3、5.3 节，后端 app/agent/dsl/nodes/human_input.py）的面板规则：
 * - 表单字段同字段声明，0–20 个，类型限 string、number、boolean、array[string]，名字不能叫 action
 *   （输出里的 action 是点的按钮）；默认值可以是常量，也可以引用变量；
 * - 按钮 1–5 个，id 就是出口名：新的按 action_1、action_2……取（不和保留的出口名、用过的 id 重复），
 *   名称必填，样式三选一；
 * - 等待时长 1–10080 分钟。
 * 纯函数，不依赖 Vue。
 */

export type HumanInputConfig = NodeConfigOf<'human_input'>;
export type HumanInputField = NonNullable<HumanInputConfig['fields']>[number];
export type HumanInputAction = NonNullable<HumanInputConfig['actions']>[number];
export type HumanInputActionStyle = HumanInputAction['style'];

/** 标题、按钮名称同后端 LABEL_MAX_LENGTH；字段、按钮数同 HUMAN_INPUT_FIELDS_MAX、HUMAN_INPUT_ACTIONS_MAX */
export const HUMAN_INPUT_TITLE_MAX_LENGTH = 50;
export const HUMAN_INPUT_FIELDS_MAX = 20;
export const HUMAN_INPUT_ACTIONS_MAX = 5;
/** 下限同发布校验：至少一个按钮 */
export const HUMAN_INPUT_ACTIONS_MIN = 1;
export const HUMAN_INPUT_ACTION_LABEL_MAX_LENGTH = 50;
/** 等待的默认时长（分钟），同后端 HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES */
export const HUMAN_INPUT_TIMEOUT_DEFAULT_MINUTES = 30;
export const HUMAN_INPUT_TIMEOUT_MIN_MINUTES = 1;
/** 同后端 HUMAN_INPUT_TIMEOUT_MAX_MINUTES（7 天） */
export const HUMAN_INPUT_TIMEOUT_MAX_MINUTES = 10080;

export const HUMAN_INPUT_FIELD_TYPES: readonly VarType[] = [
  'string',
  'number',
  'boolean',
  'array[string]',
];
export const HUMAN_INPUT_RESERVED_NAMES: readonly string[] = ['action'];
export const HUMAN_INPUT_FIELD_PREFIX = 'field';
export const HUMAN_INPUT_ACTION_STYLES: readonly HumanInputActionStyle[] = [
  'primary',
  'default',
  'danger',
];
const ACTION_ID_PREFIX = 'action';
const STRING: VarType = 'string';

export function actionsOf(node: NodeOf<'human_input'>): readonly HumanInputAction[] {
  return node.config?.actions ?? [];
}

export function fieldsOf(node: NodeOf<'human_input'>): readonly HumanInputField[] {
  return node.config?.fields ?? [];
}

/** 新的按钮：id 不和这个节点用过的重复，名称留空，默认样式 */
export function newAction(graph: Graph, node: NodeOf<'human_input'>): HumanInputAction {
  const taken = actionsOf(node).map((item) => item.id);
  return { id: nextOutletId(graph, node.id, taken, ACTION_ID_PREFIX), label: '', style: 'default' };
}

export function newHumanField(name: string, type: VarType): HumanInputField {
  return {
    name,
    type,
    label: '',
    description: '',
    required: false,
    default: null,
    options: [],
    max_length: null,
  };
}

/** 换类型：可选值、最大长度只对 string；常量默认值对不上新类型的、引用的变量（类型未必还对）清掉 */
export function retypeHumanField(field: HumanInputField, type: VarType): HumanInputField {
  const isString = type === STRING;
  const current = field.default ?? null;
  const keep = current !== null && !isRef(current) && defaultFits(current.value, type);
  return {
    ...field,
    type,
    options: isString ? (field.options ?? []) : [],
    max_length: isString ? (field.max_length ?? null) : null,
    default: keep ? current : null,
  };
}
