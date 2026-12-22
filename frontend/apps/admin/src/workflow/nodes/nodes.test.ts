import { afterEach, describe, expect, it } from 'vitest';
import '@/workflow/nodes';
import { mount, unmountAll } from '@/testing';
import { ERROR_POLICY_TYPES } from '../dsl/nodeIo';
import { NODE_TYPES, type NodeType } from '../dsl/types';
import { nodeRegistry } from './registry';

// 出口、输出、默认配置和后端的对照在 dsl/fixtures.test.ts（共用样例）

/** 生成的 NodeType 里、M2.1 还没开放的类型：各自的里程碑再登记 */
const LATER: readonly NodeType[] = [
  'llm',
  'knowledge_retrieval',
  'if_else',
  'question_classifier',
  'parameter_extractor',
  'template',
  'variable_assigner',
];
/** 以后的版本建的节点（admin-agent-v1.md 第 11.4 节）：前端不登记，显示「暂不支持的节点」 */
const UNSUPPORTED = ['code', 'skill'];

afterEach(unmountAll);

describe('registered nodes', () => {
  it('cover every generated node type, or list it as later', () => {
    const registered = nodeRegistry.all().map((spec) => spec.type);
    expect(registered).toEqual(['start', 'agent', 'answer', 'end']);
    for (const type of NODE_TYPES) {
      expect(registered.includes(type) || LATER.includes(type), type).toBe(true);
    }
    for (const type of LATER) {
      expect(nodeRegistry.get(type), type).toBeUndefined();
    }
    for (const type of UNSUPPORTED) {
      expect(NODE_TYPES as readonly string[]).not.toContain(type);
      expect(nodeRegistry.lookup(type)).toBeUndefined();
    }
  });

  it('declare where they can be used', () => {
    expect(nodeRegistry.available('chat').map((spec) => spec.type)).toEqual([
      'start',
      'agent',
      'answer',
    ]);
    expect(nodeRegistry.available('task').map((spec) => spec.type)).toEqual([
      'start',
      'agent',
      'end',
    ]);
    for (const spec of nodeRegistry.all()) {
      expect(spec.milestone, spec.type).toBe('M2.1');
      expect(spec.supportsErrorPolicy, spec.type).toBe(ERROR_POLICY_TYPES.has(spec.type));
    }
    expect(nodeRegistry.get('start')?.singleton).toBe(true);
    expect(nodeRegistry.get('end')?.singleton).toBe(true);
    expect(nodeRegistry.get('agent')?.allowInContainer).toBe(true);
    expect(nodeRegistry.get('answer')?.allowInContainer).toBe(false);
  });

  it('render the type name on the card', () => {
    for (const spec of nodeRegistry.all()) {
      const { root } = mount(spec.card, {});
      expect(root.textContent?.trim(), spec.type).not.toBe('');
      mount(spec.panel, {});
    }
  });
});
