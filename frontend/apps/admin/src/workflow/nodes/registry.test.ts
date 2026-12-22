import { describe, expect, it } from 'vitest';
import { type AgentKind, NODE_TYPES, type NodeConfigOf, type NodeType } from '../dsl/types';
import {
  createNodeRegistry,
  CURRENT_MILESTONE,
  milestoneReached,
  nodeRegistry,
  registerNode,
} from './registry';
import {
  type AnyNodeSpec,
  defineNodeSpec,
  MILESTONES,
  type Milestone,
  type NodeSpec,
} from './spec';

const Blank = { render: () => null };

function fakeSpec<T extends NodeType>(
  type: T,
  milestone: Milestone = 'M2.1',
  kinds: readonly AgentKind[] = ['chat', 'task'],
): NodeSpec<T> {
  return defineNodeSpec<T>({
    type,
    milestone,
    icon: Blank,
    idPrefix: type,
    kinds,
    allowInContainer: true,
    supportsErrorPolicy: false,
    defaultConfig: () => ({}) as NodeConfigOf<T>,
    outlets: () => [{ id: 'out' }],
    outputs: () => [],
    card: Blank,
    panel: Blank,
  });
}

function types(specs: readonly AnyNodeSpec[]): string[] {
  return specs.map((spec) => spec.type);
}

describe('node registry', () => {
  it('registers and looks up node specs by type', () => {
    const answer = fakeSpec('answer', 'M2.1', ['chat']);
    const registry = createNodeRegistry([fakeSpec('start')]);
    registry.register(answer);

    expect(registry.get('answer')).toBe(answer);
    expect(registry.lookup('answer')).toBe(answer);
    expect(types(registry.all())).toEqual(['start', 'answer']);
    expect(registry.get('llm')).toBeUndefined();
    // 以后的版本建的节点（code、skill）没有登记项
    expect(registry.lookup('code')).toBeUndefined();
  });

  it('refuses to register a type twice', () => {
    const registry = createNodeRegistry([fakeSpec('start')]);
    expect(() => registry.register(fakeSpec('start'))).toThrow(/start/);
  });

  it('types the config by the node type in a spec literal', () => {
    const registry = createNodeRegistry();
    registry.register({
      type: 'answer',
      milestone: 'M2.1',
      icon: Blank,
      idPrefix: 'answer',
      kinds: ['chat'],
      allowInContainer: true,
      supportsErrorPolicy: false,
      defaultConfig: () => ({ text: '' }),
      // config 推断为 AnswerConfig：text 是模板原文
      outlets: (config) => (config.text ? [{ id: 'out' }] : []),
      outputs: () => [],
      card: Blank,
      panel: Blank,
    });
    const answer = registry.get('answer');
    expect(answer?.defaultConfig({ kind: 'chat' })).toEqual({ text: '' });
    expect(answer?.outlets({ text: '{{#start.query#}}' })).toEqual([{ id: 'out' }]);
  });

  it('offers only the nodes of this agent kind that the milestone has reached', () => {
    const registry = createNodeRegistry([
      fakeSpec('start'),
      fakeSpec('answer', 'M2.1', ['chat']),
      fakeSpec('end', 'M2.1', ['task']),
      fakeSpec('llm', 'M2.2'),
    ]);

    expect(types(registry.available('chat', 'M2.1'))).toEqual(['start', 'answer']);
    expect(types(registry.available('task', 'M2.2'))).toEqual(['start', 'end', 'llm']);
    expect(types(registry.available('chat'))).toEqual(
      types(registry.available('chat', CURRENT_MILESTONE)),
    );
  });

  it('orders milestones', () => {
    expect(milestoneReached('M2.1', 'M2.1')).toBe(true);
    expect(milestoneReached('M2.1', 'M2.4')).toBe(true);
    expect(milestoneReached('M2.3', 'M2.2')).toBe(false);
    expect(MILESTONES).toContain(CURRENT_MILESTONE);
  });

  it('registers into the global registry', () => {
    // 每个测试文件的模块是独立的：这里登记的不会带进别的测试
    const end = fakeSpec('end', 'M2.1', ['task']);
    registerNode(end);
    expect(nodeRegistry.get('end')).toBe(end);
    expect(() => registerNode(fakeSpec('end'))).toThrow(/end/);
    for (const spec of nodeRegistry.all()) {
      expect(NODE_TYPES).toContain(spec.type);
    }
  });
});
