import type { ConfigPath } from '../../dsl/graph';
import type { VarType } from '../../dsl/types';

/**
 * 开始节点的输入字段（agent-v1.md 第 3.2 节）：能用的类型、保留名同后端 app/agent/dsl/nodes/start.py
 * （两种类型都保留 query、files），最多 20 个（bounds.ts 的 FIELD_DECL_MAX）。
 * 简单表单的「输入字段」和画布上开始节点的面板都用 StartInputsField。
 */

export const START_INPUT_TYPES: readonly VarType[] = [
  'string',
  'number',
  'boolean',
  'array[string]',
];
export const START_RESERVED_NAMES: readonly string[] = ['query', 'files'];
/** 新建的输入叫 input_1、input_2…… */
export const START_INPUT_PREFIX = 'input';
/** 输入在 config 里的路径 */
export const INPUTS_BASE: ConfigPath = ['inputs'];
