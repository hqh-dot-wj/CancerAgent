import type { ConfigPath } from '../../dsl/graph';
import type { VarType } from '../../dsl/types';

/**
 * 参数提取的参数（agent-v1.md 第 3.2 节，后端 app/agent/dsl/nodes/parameter_extractor.py）：字段声明，1–20 个，
 * 类型限 string、number、boolean、array[string]、array[number]；不能叫 missing（另一个输出的名字）。
 */

export const PARAMETERS_BASE: ConfigPath = ['parameters'];
/** 至少一个参数：只剩一行时「删除」不可点 */
export const PARAMETERS_MIN = 1;
/** 同后端 PARAMETERS_MAX */
export const PARAMETERS_MAX = 20;
/** 同后端 PARAMETER_TYPES，按下拉框的顺序 */
export const PARAMETER_TYPES: readonly VarType[] = [
  'string',
  'number',
  'boolean',
  'array[string]',
  'array[number]',
];
/** 同后端 PARAMETER_RESERVED_NAMES */
export const PARAMETER_RESERVED_NAMES: readonly string[] = ['missing'];
/** 新建行的名字：param_1、param_2…… */
export const PARAMETER_NAME_PREFIX = 'param';
