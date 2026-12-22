import type { NodeSpec } from '../nodes/spec';
import { templateRefs } from './template';
import type { Graph } from './types';

/**
 * 新节点的 id（admin-agent-v1.md 第 4.3 节）：前缀加序号，如 llm_1，之后不能改。
 * 序号取图里同前缀的最大序号加 1，不填空缺。除了现有的节点，连线、位置和引用里出现过的 id 也算：
 * 删掉的节点可能还被模板、引用或悬空的线指着，复用它的 id 会让这些引用指向新节点。
 */

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** 配置里引用到的命名空间：{ref: [节点 id, 名字]} 的第一段，和模板占位符的节点 id */
function collectRefs(value: unknown, found: Set<string>): void {
  if (typeof value === 'string') {
    templateRefs(value).forEach(([namespace]) => found.add(namespace));
    return;
  }
  if (Array.isArray(value)) {
    value.forEach((item) => collectRefs(item, found));
    return;
  }
  if (!isRecord(value)) {
    return;
  }
  const { ref } = value;
  if (Array.isArray(ref) && typeof ref[0] === 'string') {
    found.add(ref[0]);
  }
  Object.values(value).forEach((item) => collectRefs(item, found));
}

/** 图里用过的 id：节点、连线两端、位置的键，以及配置里引用到的 */
function usedIds(graph: Graph): Set<string> {
  const found = new Set<string>(Object.keys(graph.layout ?? {}));
  for (const node of graph.nodes ?? []) {
    found.add(node.id);
    collectRefs(node.config, found);
  }
  for (const edge of graph.edges ?? []) {
    found.add(edge.source);
    found.add(edge.target);
  }
  return found;
}

/** 前缀加序号的新 id：llm_1、llm_2……序号取用过的同前缀 id 的最大序号加 1 */
export function nextNodeId(graph: Graph, prefix: string): string {
  const pattern = new RegExp(`^${escapeRegExp(prefix)}_(\\d+)$`);
  let max = 0;
  for (const id of usedIds(graph)) {
    const match = pattern.exec(id);
    if (match) {
      max = Math.max(max, Number(match[1]));
    }
  }
  return `${prefix}_${max + 1}`;
}

/** 按登记项给新节点取 id：开始、结束这种整张图只有一个的节点，id 就是前缀（start、end） */
export function nodeIdFor(graph: Graph, spec: Pick<NodeSpec, 'idPrefix' | 'singleton'>): string {
  return spec.singleton ? spec.idPrefix : nextNodeId(graph, spec.idPrefix);
}
