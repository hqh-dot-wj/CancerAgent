import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { findNode } from './graph';
import {
  addEdge,
  addNode,
  CONTAINER_FORBIDDEN_TYPES,
  duplicateNode,
  moveNodes,
  neighborsOf,
  placementIssue,
  removeEdges,
  removeNodes,
  setLayout,
} from './structure';
import type { AnyNode, Graph } from './types';

function templateNode(id: string, parentId: string | null = null): AnyNode {
  return {
    id,
    type: 'template',
    title: '',
    parent_id: parentId,
    error_policy: null,
    config: { template: '' },
  };
}

function edgeKeys(graph: Graph): string[] {
  return (graph.edges ?? []).map((edge) => `${edge.source}:${edge.source_handle}->${edge.target}`);
}

function nodeIds(graph: Graph): string[] {
  return (graph.nodes ?? []).map((node) => node.id);
}

describe('addNode', () => {
  it('appends the node with its position, and connects it in the same step', () => {
    const graph = sampleGraph('chat');
    const next = addNode(
      graph,
      templateNode('tpl_1'),
      { x: 280, y: 0 },
      { source: 'agent', source_handle: 'out', target: 'tpl_1' },
    );
    expect(nodeIds(next)).toEqual(['start', 'agent', 'answer', 'tpl_1']);
    expect(next.layout?.tpl_1).toEqual({ x: 280, y: 0 });
    expect(edgeKeys(next)).toContain('agent:out->tpl_1');
    expect(findNode(next, 'agent')).toBe(findNode(graph, 'agent'));
  });

  it('ignores a node whose id is taken', () => {
    const graph = sampleGraph('chat');
    expect(addNode(graph, templateNode('agent'), { x: 0, y: 0 })).toBe(graph);
  });
});

describe('removeNodes', () => {
  it('removes the nodes with their edges and positions', () => {
    const graph = {
      ...sampleGraph('chat'),
      layout: { agent: { x: 1, y: 2 }, start: { x: 0, y: 0 } },
    };
    const next = removeNodes(graph, ['agent']);
    expect(nodeIds(next)).toEqual(['start', 'answer']);
    expect(next.edges).toEqual([]);
    expect(next.layout).toEqual({ start: { x: 0, y: 0 } });
  });

  it('removes the selected edges in the same step, and the children of a removed container', () => {
    const base = addNode(sampleGraph('chat'), templateNode('loop_1'), { x: 0, y: 0 });
    const graph = addNode(base, templateNode('tpl_1', 'loop_1'), { x: 10, y: 10 });
    const next = removeNodes(
      graph,
      ['loop_1'],
      [{ source: 'start', source_handle: 'out', target: 'agent' }],
    );
    expect(nodeIds(next)).toEqual(['start', 'agent', 'answer']);
    expect(edgeKeys(next)).toEqual(['agent:out->answer']);
  });

  it('returns the same graph when nothing is removed', () => {
    const graph = sampleGraph('chat');
    expect(removeNodes(graph, ['ghost'])).toBe(graph);
    expect(removeEdges(graph, [{ source: 'answer', source_handle: 'out', target: 'start' }])).toBe(
      graph,
    );
  });
});

describe('moveNodes', () => {
  it('moves the nodes and keeps the container size', () => {
    const graph = {
      ...sampleGraph('chat'),
      layout: { agent: { x: 0, y: 0, width: 400, height: 300 } },
    };
    const next = moveNodes(graph, { agent: { x: 16, y: 32 }, start: { x: -16, y: 0 } });
    expect(next.layout).toEqual({
      agent: { x: 16, y: 32, width: 400, height: 300 },
      start: { x: -16, y: 0 },
    });
  });

  it('ignores unknown nodes and unchanged positions', () => {
    const graph = { ...sampleGraph('chat'), layout: { agent: { x: 0, y: 0 } } };
    expect(moveNodes(graph, { agent: { x: 0, y: 0 }, ghost: { x: 1, y: 1 } })).toBe(graph);
  });
});

describe('edges', () => {
  it('adds an edge once, defaulting the handle to out', () => {
    const graph = sampleGraph('chat');
    const next = addEdge(graph, { source: 'start', source_handle: '', target: 'answer' });
    expect(edgeKeys(next)).toContain('start:out->answer');
    expect(addEdge(next, { source: 'start', source_handle: 'out', target: 'answer' })).toBe(next);
  });

  it('removes edges by source, handle and target', () => {
    const graph = sampleGraph('chat');
    const next = removeEdges(graph, [{ source: 'agent', source_handle: 'out', target: 'answer' }]);
    expect(edgeKeys(next)).toEqual(['start:out->agent']);
  });

  it('lists the neighbors of a set of nodes', () => {
    expect(neighborsOf(sampleGraph('chat'), new Set(['agent']))).toEqual(['start', 'answer']);
  });
});

describe('duplicateNode', () => {
  it('copies the node under a new id at the given position, without edges', () => {
    const graph = sampleGraph('chat');
    const next = duplicateNode(graph, 'agent', 'agent_1', { x: 32, y: 32 });
    const copy = findNode(next, 'agent_1');
    expect(copy).toMatchObject({ type: 'agent', config: findNode(graph, 'agent')?.config });
    expect(next.layout?.agent_1).toEqual({ x: 32, y: 32 });
    expect(next.edges).toEqual(graph.edges);
    expect(duplicateNode(graph, 'ghost', 'x_1', { x: 0, y: 0 })).toBe(graph);
  });
});

describe('setLayout', () => {
  it('replaces the layout, and keeps the graph when the content is the same', () => {
    const graph = { ...sampleGraph('chat'), layout: { agent: { x: 1, y: 2 } } };
    expect(setLayout(graph, { agent: { x: 1, y: 2, width: null } })).toBe(graph);
    const next = setLayout(graph, { start: { x: 0, y: 0 } });
    expect(next.layout).toEqual({ start: { x: 0, y: 0 } });
  });
});

describe('placementIssue', () => {
  const loop: AnyNode = {
    id: 'loop_1',
    type: 'loop',
    title: '',
    parent_id: null,
    error_policy: null,
    config: { max_iterations: 10 },
  };
  const graph = addNode(sampleGraph('chat'), loop, { x: 0, y: 0, width: 480, height: 240 });

  it('allows anything on the main graph and ordinary nodes inside a container', () => {
    expect(placementIssue(graph, 'answer', null)).toBeNull();
    expect(placementIssue(graph, 'template', 'loop_1')).toBeNull();
  });

  it('reports nodes that cannot go into a container, and parents that are not containers', () => {
    for (const type of CONTAINER_FORBIDDEN_TYPES) {
      expect(placementIssue(graph, type, 'loop_1'), type).toBe('CONTAINER_NODE_FORBIDDEN');
    }
    expect(placementIssue(graph, 'template', 'agent')).toBe('FIELD_INVALID');
    expect(placementIssue(graph, 'template', 'ghost')).toBe('FIELD_INVALID');
  });
});
