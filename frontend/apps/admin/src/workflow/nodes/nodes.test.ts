import { describe, expect, it } from 'vitest';
import '@/workflow/nodes';
import { ERROR_POLICY_TYPES } from '../dsl/nodeIo';
import { type AgentKind, NODE_TYPES, type NodeType } from '../dsl/types';
import { nodeRegistry } from './registry';
import type { Milestone } from './spec';

// 出口、输出、默认配置和后端的对照在 dsl/fixtures.test.ts（共用样例）；卡片、面板的测试在各节点目录里

const BOTH: readonly AgentKind[] = ['chat', 'task'];

/** 每种节点的里程碑和能用在哪种智能体里（admin-agent-v1.md 第 4.3 节的表） */
const EXPECTED: Record<NodeType, { milestone: Milestone; kinds: readonly AgentKind[] }> = {
  start: { milestone: 'M2.1', kinds: BOTH },
  agent: { milestone: 'M2.1', kinds: BOTH },
  llm: { milestone: 'M2.2', kinds: BOTH },
  knowledge_retrieval: { milestone: 'M2.2', kinds: BOTH },
  if_else: { milestone: 'M2.2', kinds: BOTH },
  question_classifier: { milestone: 'M2.2', kinds: BOTH },
  parameter_extractor: { milestone: 'M2.2', kinds: BOTH },
  template: { milestone: 'M2.2', kinds: BOTH },
  variable_assigner: { milestone: 'M2.2', kinds: ['chat'] },
  answer: { milestone: 'M2.1', kinds: ['chat'] },
  end: { milestone: 'M2.1', kinds: ['task'] },
  tool: { milestone: 'M2.3', kinds: BOTH },
  human_input: { milestone: 'M2.3', kinds: BOTH },
  http_request: { milestone: 'M2.3', kinds: BOTH },
  iteration: { milestone: 'M2.4', kinds: BOTH },
  loop: { milestone: 'M2.4', kinds: BOTH },
  aggregator: { milestone: 'M2.4', kinds: BOTH },
  subflow: { milestone: 'M2.4', kinds: BOTH },
  // executor-v1.md 9.1
  code: { milestone: 'M3', kinds: BOTH },
  // store-v1.md 11.1
  skill: { milestone: 'M4', kinds: BOTH },
};

/** 以后的版本建的节点（admin-agent-v1.md 第 11.4 节）：前端不登记，显示「暂不支持的节点」 */
const UNSUPPORTED = ['future_node'];

function sorted(values: readonly string[]): string[] {
  return [...values].sort();
}

describe('registered nodes', () => {
  it.each(NODE_TYPES)('%s is registered as designed', (type) => {
    const spec = nodeRegistry.get(type);

    expect(spec, type).toBeDefined();
    expect(spec?.milestone).toBe(EXPECTED[type].milestone);
    expect(sorted(spec?.kinds ?? [])).toEqual(sorted(EXPECTED[type].kinds));
    expect(spec?.supportsErrorPolicy).toBe(ERROR_POLICY_TYPES.has(type));
  });

  it('leave the later versions unregistered', () => {
    for (const type of UNSUPPORTED) {
      expect(NODE_TYPES as readonly string[]).not.toContain(type);
      expect(nodeRegistry.lookup(type)).toBeUndefined();
    }
  });

  it('mark the singletons and what stays out of containers', () => {
    expect(nodeRegistry.get('start')?.singleton).toBe(true);
    expect(nodeRegistry.get('end')?.singleton).toBe(true);
    expect(nodeRegistry.get('agent')?.allowInContainer).toBe(true);
    expect(nodeRegistry.get('answer')?.allowInContainer).toBe(false);
    expect(nodeRegistry.get('code')?.allowInContainer).toBe(true);
    expect(nodeRegistry.get('skill')?.allowInContainer).toBe(true);
  });

  it.each(BOTH)('offer every node a %s agent can use', (kind) => {
    const usable = NODE_TYPES.filter((type) => EXPECTED[type].kinds.includes(kind));

    expect(sorted(nodeRegistry.available(kind).map((spec) => spec.type))).toEqual(sorted(usable));
  });
});
