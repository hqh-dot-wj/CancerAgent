import type { NodeChange } from '@xyflow/vue';
import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { findNode } from '../dsl/graph';
import type { AnyNode, Graph, Issue } from '../dsl/types';
import {
  applySelection,
  connectOp,
  containersFirst,
  draggingPositions,
  edgeKeyOf,
  faultyEdgeIds,
  issuesByNode,
  mapCanvasNodes,
  moveOp,
  type NodeView,
  removeOp,
  resizeOp,
  resizingSizes,
  toCanvasEdges,
  toCanvasNode,
} from './mapping';

/** 容器类型（M2.4）还没有：容器只看子节点的 parent_id，这里都用模板节点 */
function node(id: string, parentId: string | null = null): AnyNode {
  return { id, type: 'template', title: '', parent_id: parentId, error_policy: null };
}

/** 样例图（开始、智能体、回复）里的节点 */
function sampleNode(id: string): AnyNode {
  const found = findNode(sampleGraph('chat'), id);
  if (!found) {
    throw new Error(`样例图里没有 ${id}`);
  }
  return found;
}

const VIEW: NodeView = { position: { x: 10, y: 20 }, selected: false };

function issue(fields: Partial<Issue>): Issue {
  return { code: 'EDGE_DANGLING', level: 'error', message: '', ...fields };
}

describe('DSL → Vue Flow', () => {
  it('maps a node: type as node type, data carries only the id, start cannot be deleted', () => {
    expect(toCanvasNode(sampleNode('agent'), VIEW)).toEqual({
      id: 'agent',
      type: 'agent',
      position: { x: 10, y: 20 },
      data: { nodeId: 'agent' },
      selected: false,
      deletable: true,
    });
    expect(toCanvasNode(sampleNode('start'), VIEW).deletable).toBe(false);
  });

  it('puts children inside their container with the container size', () => {
    const child = toCanvasNode(node('tpl', 'loop_1'), VIEW);
    expect(child).toMatchObject({ parentId: 'loop_1', extent: 'parent' });
    const container = toCanvasNode(node('loop_1'), {
      ...VIEW,
      size: { width: 400, height: 300 },
    });
    expect(container).toMatchObject({ width: 400, height: 300 });
  });

  it('draws a node whose parent is not a container on the main graph', () => {
    const stray = toCanvasNode(node('tpl', 'agent'), { ...VIEW, parentId: null });
    expect(stray.parentId).toBeUndefined();
    expect(stray.extent).toBeUndefined();
    const first = mapCanvasNodes([node('tpl', 'loop_1')], () => VIEW, new Map());
    const moved = mapCanvasNodes(
      [first.cache.get('tpl')?.node ?? node('tpl')],
      () => ({ ...VIEW, parentId: null }),
      first.cache,
    );
    expect(moved.nodes[0]).not.toBe(first.nodes[0]);
  });

  it('orders containers before their children and keeps the rest in place', () => {
    const nodes = [node('a', 'outer'), node('outer'), node('b')];
    expect(containersFirst(nodes).map((item) => item.id)).toEqual(['outer', 'b', 'a']);
    const nested = [node('c', 'inner'), node('inner', 'outer'), node('outer')];
    expect(containersFirst(nested).map((item) => item.id)).toEqual(['outer', 'inner', 'c']);
  });

  it('reuses the flow node when neither the DSL node nor its view changed', () => {
    const nodes = sampleGraph('chat').nodes ?? [];
    const first = mapCanvasNodes(nodes, () => VIEW, new Map());
    const second = mapCanvasNodes(nodes, () => VIEW, first.cache);
    expect(second.nodes[0]).toBe(first.nodes[0]);
    const moved = mapCanvasNodes(
      nodes,
      (item) => (item.id === 'agent' ? { ...VIEW, position: { x: 99, y: 0 } } : VIEW),
      second.cache,
    );
    expect(moved.nodes[0]).toBe(first.nodes[0]);
    expect(moved.nodes[1]).not.toBe(first.nodes[1]);
    expect(moved.nodes[1]?.position).toEqual({ x: 99, y: 0 });
  });

  it('maps edges with the edge id, handles and selection; dangling and duplicate edges are skipped', () => {
    const graph: Graph = {
      ...sampleGraph('chat'),
      edges: [
        { source: 'start', source_handle: 'out', target: 'agent' },
        { source: 'start', source_handle: 'out', target: 'agent' },
        { source: 'agent', source_handle: '', target: 'answer' },
        { source: 'agent', source_handle: 'out', target: 'gone' },
      ],
    };
    const edges = toCanvasEdges(
      graph,
      new Set(['agent:out->answer']),
      new Set(['start:out->agent']),
    );
    expect(edges).toEqual([
      {
        id: 'start:out->agent',
        source: 'start',
        target: 'agent',
        sourceHandle: 'out',
        targetHandle: 'in',
        selected: false,
        class: 'is-faulty',
      },
      {
        id: 'agent:out->answer',
        source: 'agent',
        target: 'answer',
        sourceHandle: 'out',
        targetHandle: 'in',
        selected: true,
        class: undefined,
      },
    ]);
  });

  it('finds the edges named by issues and groups issues by node', () => {
    const issues = [
      issue({ edge: { source: 'a', source_handle: 'out', target: 'b' }, node_id: 'a' }),
      issue({ node_id: 'a', code: 'FIELD_REQUIRED' }),
      issue({ node_id: null, code: 'START_MISSING' }),
    ];
    expect([...faultyEdgeIds(issues)]).toEqual(['a:out->b']);
    expect([...issuesByNode(issues).keys()]).toEqual(['a']);
    expect(issuesByNode(issues).get('a')).toHaveLength(2);
  });
});

describe('Vue Flow → operations', () => {
  const position = (id: string, x: number, dragging: boolean): NodeChange => ({
    id,
    type: 'position',
    position: { x, y: 0 },
    dragging,
  });

  it('keeps positions while dragging, and moves the nodes once the drag ends', () => {
    expect(draggingPositions([position('agent', 30, true)]).get('agent')).toEqual({ x: 30, y: 0 });
    expect(moveOp([position('agent', 30, true)])).toBeNull();
    expect(moveOp([position('agent', 48, false), position('answer', 96, false)])).toEqual({
      type: 'nodes.move',
      positions: { agent: { x: 48, y: 0 }, answer: { x: 96, y: 0 } },
    });
  });

  it('ignores dimension changes', () => {
    const change: NodeChange = {
      id: 'agent',
      type: 'dimensions',
      dimensions: { width: 1, height: 1 },
    };
    expect(moveOp([change])).toBeNull();
    const selected = new Set(['agent']);
    expect(applySelection(selected, [change])).toBe(selected);
  });

  it('resizes a container live, and writes the size into the layout when done', () => {
    const live: NodeChange = {
      id: 'loop_1',
      type: 'dimensions',
      resizing: true,
      dimensions: { width: 512, height: 260 },
    };
    expect(resizingSizes([live]).get('loop_1')).toEqual({ width: 512, height: 260 });
    expect(resizeOp(sampleGraph('chat'), [live], () => ({ x: 0, y: 0 }))).toBeNull();
    const graph = { ...sampleGraph('chat'), layout: { agent: { x: 5, y: 6 } } };
    const done: NodeChange = {
      ...live,
      resizing: false,
      dimensions: { width: 512.4, height: 260 },
    };
    expect(resizeOp(graph, [done], () => ({ x: 32, y: 48 }))).toEqual({
      type: 'graph.layout',
      layout: { agent: { x: 5, y: 6 }, loop_1: { x: 32, y: 48, width: 512, height: 260 } },
    });
  });

  it('applies select changes to the selection only', () => {
    const next = applySelection(new Set(['agent']), [
      { id: 'agent', type: 'select', selected: false },
      { id: 'answer', type: 'select', selected: true },
    ]);
    expect([...next]).toEqual(['answer']);
  });

  it('removes nodes with the selected edges in one operation, never the start node', () => {
    const graph = sampleGraph('chat');
    const edge = { source: 'agent', source_handle: 'out', target: 'answer' };
    expect(removeOp(graph, ['start', 'agent'], [edge])).toEqual({
      type: 'nodes.remove',
      nodeIds: ['agent'],
      edges: [edge],
    });
    expect(removeOp(graph, ['start'], [edge])).toEqual({ type: 'edges.remove', edges: [edge] });
    expect(removeOp(graph, ['start'], [])).toBeNull();
  });

  it('connects only what passes the checks', () => {
    const graph = sampleGraph('chat');
    const connection = {
      source: 'agent',
      target: 'answer',
      sourceHandle: null,
      targetHandle: 'in',
    };
    expect(connectOp(graph, connection)).toBeNull();
    expect(connectOp(graph, { ...connection, source: 'start' })).toEqual({
      type: 'edge.add',
      edge: { source: 'start', source_handle: 'out', target: 'answer' },
    });
    expect(edgeKeyOf({ source: 'a', target: 'b', sourceHandle: 'case_1' })).toEqual({
      source: 'a',
      source_handle: 'case_1',
      target: 'b',
    });
  });
});
