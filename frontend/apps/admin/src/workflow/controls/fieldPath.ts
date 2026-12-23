import { type ConfigEdit, type ConfigPath, type GraphOp, jsonPointer } from '../dsl/graph';

/**
 * 控件的修改和问题用同一套路径：控件收 nodeId 和 base（它编辑的值在 config 里的路径），
 * 改动 emit node.config 操作，问题按同一路径的 JSON Pointer 取（admin-agent-v1.md 第 4.6 节）。
 * 指针用 dsl/graph.ts 的 configPointer、jsonPointer，和编辑器记 staleFields 的口径一致。
 */

/** 图上 limits 的一项：/limits/timeout_seconds（问题的 node_id 为 null） */
export function graphLimitPointer(name: string): string {
  return jsonPointer(['limits', name]);
}

/** 改节点 config 里的一个字段；value 为 undefined 时删掉这个键。also 是同一步里一起改的其他字段 */
export function configOp(
  nodeId: string,
  path: ConfigPath,
  value: unknown,
  also?: readonly ConfigEdit[],
): GraphOp {
  return { type: 'node.config', nodeId, path, value, ...(also ? { also } : {}) };
}
