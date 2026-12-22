import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { stubSpec } from '@/testing/vueflow';
import type { AnyNode, Graph, NodeOf } from '../dsl/types';
import { createNodeRegistry } from '../nodes/registry';
import { nodeOutlets } from './outlets';

const registry = createNodeRegistry([
  stubSpec('start', { singleton: true, allowInContainer: false }),
  stubSpec('agent'),
  stubSpec('answer', { kinds: ['chat'], allowInContainer: false }),
  stubSpec('end', { kinds: ['task'], singleton: true, allowInContainer: false }),
  stubSpec('if_else'),
]);

describe('nodeOutlets', () => {
  const graph = sampleGraph('chat');
  const start = graph.nodes?.[0];

  it('lets the frame draw a single out', () => {
    expect(start && nodeOutlets(registry, graph, start)).toEqual({
      frame: 'out',
      error: false,
      orphans: [],
      all: ['out'],
    });
  });

  it('leaves several outlets to the card and adds error for the fail branch', () => {
    const branch: NodeOf<'if_else'> = {
      id: 'if_1',
      type: 'if_else',
      title: '',
      parent_id: null,
      error_policy: { on_error: 'fail_branch' },
      config: { cases: [{ id: 'case_1' }] },
    };
    expect(nodeOutlets(registry, graph, branch)).toEqual({
      frame: null,
      error: true,
      orphans: [],
      all: ['case_1', 'else', 'error'],
    });
  });

  it('keeps the used outlets of an unregistered node', () => {
    const unregistered: AnyNode = {
      id: 'llm_1',
      type: 'llm',
      title: '',
      parent_id: null,
      error_policy: null,
    };
    const withEdge: Graph = {
      ...graph,
      edges: [...(graph.edges ?? []), { source: 'llm_1', source_handle: 'ok', target: 'answer' }],
    };
    expect(nodeOutlets(registry, withEdge, unregistered)).toMatchObject({
      frame: null,
      orphans: ['ok'],
    });
  });
});
