import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import { stubSpec } from '@/testing/vueflow';
import { findNode } from '../dsl/graph';
import type { AnyNode, Graph } from '../dsl/types';
import {
  createNode,
  DUPLICATE_OFFSET,
  duplicateOp,
  insertAfterOp,
  insertAtOp,
  insertIntoOp,
  outletContainer,
  type Placement,
  selectedContainer,
} from './insert';
import {
  CONTAINER_HEADER,
  CONTAINER_PADDING,
  DEFAULT_CONTAINER_SIZE,
  DEFAULT_NODE_SIZE,
  PLACE_OFFSET_X,
} from './layout';

const template = stubSpec('template', { defaultConfig: () => ({ template: '' }) });
const end = stubSpec('end', { singleton: true });
const answer = stubSpec('answer', { allowInContainer: false });
const loopSpec = stubSpec('loop', { container: true, allowInContainer: false });

/** start、agent、answer 从左到右，间距 280 */
const GRAPH: Graph = {
  ...sampleGraph('chat'),
  layout: { start: { x: 0, y: 0 }, agent: { x: 280, y: 0 }, answer: { x: 560, y: 0 } },
};

const placement: Placement = {
  positionOf: (id) => ({ x: GRAPH.layout?.[id]?.x ?? 0, y: GRAPH.layout?.[id]?.y ?? 0 }),
  sizeOf: () => DEFAULT_NODE_SIZE,
};

function sourceOf(id: string): AnyNode {
  const node = findNode(GRAPH, id);
  if (!node) {
    throw new Error(`没有 ${id}`);
  }
  return node;
}

describe('createNode', () => {
  it('builds a node from the spec: prefixed id, empty title, default config', () => {
    expect(createNode(GRAPH, template, null)).toEqual({
      id: 'template_1',
      type: 'template',
      title: '',
      parent_id: null,
      error_policy: null,
      config: { template: '' },
    });
    expect(createNode(sampleGraph('task'), end, null).id).toBe('end');
  });

  it('writes the config the spec gives to new nodes, when there is one', () => {
    const spec = stubSpec('template', {
      defaultConfig: () => ({ template: '' }),
      newConfig: ({ kind }) => ({ template: kind }),
    });
    expect(createNode(GRAPH, spec, null).config).toEqual({ template: 'chat' });
  });
});

describe('insertAfterOp', () => {
  it('adds the node right of its source and connects the outlet in the same step', () => {
    const op = insertAfterOp(
      GRAPH,
      { source: sourceOf('start'), outletId: 'out' },
      template,
      placement,
    );
    expect(op).toMatchObject({
      type: 'node.add',
      node: { id: 'template_1', parent_id: null },
      edge: { source: 'start', source_handle: 'out', target: 'template_1' },
    });
    // 右侧 280px 是 agent：往下错开
    expect(op?.type === 'node.add' && op.position.x).toBe(PLACE_OFFSET_X);
    expect(op?.type === 'node.add' && op.position.y).toBeGreaterThanOrEqual(
      DEFAULT_NODE_SIZE.height,
    );
  });

  it('puts the node into the container for its body outlet, and next to inner nodes', () => {
    const graph = withLoop();
    const loop = findNode(graph, 'loop_1') as AnyNode;
    const op = insertAfterOp(graph, { source: loop, outletId: 'body' }, template, placement);
    expect(op).toMatchObject({
      node: { parent_id: 'loop_1' },
      edge: { source_handle: 'body' },
      position: { x: CONTAINER_PADDING },
    });
    const inner = findNode(graph, 'tpl_in') as AnyNode;
    const next = insertAfterOp(graph, { source: inner, outletId: 'out' }, template, placement);
    expect(next).toMatchObject({ node: { parent_id: 'loop_1' } });
    expect(outletContainer(graph, loop, 'out')).toBeNull();
  });

  it('does not put nodes that cannot go into a container there', () => {
    const graph = withLoop();
    const loop = findNode(graph, 'loop_1') as AnyNode;
    expect(insertAfterOp(graph, { source: loop, outletId: 'body' }, answer, placement)).toBeNull();
    expect(
      insertAfterOp(graph, { source: loop, outletId: 'body' }, loopSpec, placement),
    ).toBeNull();
  });

  it('gives a new container its default size', () => {
    const op = insertAfterOp(
      GRAPH,
      { source: sourceOf('agent'), outletId: 'out' },
      loopSpec,
      placement,
    );
    expect(op).toMatchObject({ position: DEFAULT_CONTAINER_SIZE });
  });
});

function withId<T extends AnyNode>(node: T, id: string): T {
  return { ...node, id };
}

/** 样例图里加一个循环 loop_1，里面一个模板 tpl_in */
function withLoop(): Graph {
  const loop = withId(createNode(GRAPH, loopSpec, null), 'loop_1');
  const inner = withId(createNode(GRAPH, template, 'loop_1'), 'tpl_in');
  return {
    ...GRAPH,
    nodes: [...(GRAPH.nodes ?? []), loop, inner],
    layout: { ...GRAPH.layout, loop_1: { x: 0, y: 200, ...DEFAULT_CONTAINER_SIZE } },
  };
}

describe('insertIntoOp and selectedContainer', () => {
  const sized: Placement = {
    ...placement,
    sizeOf: (id) => (id === 'loop_1' ? DEFAULT_CONTAINER_SIZE : DEFAULT_NODE_SIZE),
  };

  it('drops into the container where released, or finds a free spot inside', () => {
    const graph = withLoop();
    const dropped = insertIntoOp(
      graph,
      template,
      { containerId: 'loop_1', point: { x: 300, y: 120 } },
      sized,
    );
    expect(dropped).toMatchObject({ node: { parent_id: 'loop_1' }, position: { x: 176, y: 80 } });
    const clicked = insertIntoOp(graph, template, { containerId: 'loop_1', point: null }, sized);
    expect(clicked).toMatchObject({ position: { x: CONTAINER_PADDING } });
    // 松手处在标题栏上：不压住标题栏
    const top = insertIntoOp(
      graph,
      template,
      { containerId: 'loop_1', point: { x: 0, y: 0 } },
      sized,
    );
    expect(top).toMatchObject({ position: { x: CONTAINER_PADDING, y: CONTAINER_HEADER } });
    expect(insertIntoOp(graph, answer, { containerId: 'loop_1', point: null }, sized)).toBeNull();
  });

  it('targets the selected container, or the container of the selected node', () => {
    const graph = withLoop();
    expect(selectedContainer(graph, new Set(['loop_1']))).toBe('loop_1');
    expect(selectedContainer(graph, new Set(['tpl_in']))).toBe('loop_1');
    expect(selectedContainer(graph, new Set(['agent']))).toBeNull();
    expect(selectedContainer(graph, new Set(['loop_1', 'agent']))).toBeNull();
    expect(selectedContainer(graph, new Set())).toBeNull();
  });
});

describe('insertAtOp and duplicateOp', () => {
  it('drops the node where it was released, or finds a free spot near the centre', () => {
    expect(insertAtOp(GRAPH, template, { x: 0, y: 0 }, null)).toMatchObject({
      type: 'node.add',
      position: { x: 0, y: 0 },
    });
    const placed = insertAtOp(GRAPH, template, { x: 0, y: 0 }, placement);
    expect(placed.type === 'node.add' && placed.position.y).toBeGreaterThanOrEqual(
      DEFAULT_NODE_SIZE.height,
    );
  });

  it('copies a node under a new id, a little offset', () => {
    expect(duplicateOp(GRAPH, sourceOf('agent'), stubSpec('agent'), placement)).toEqual({
      type: 'node.duplicate',
      nodeId: 'agent',
      newId: 'agent_1',
      position: { x: 280 + DUPLICATE_OFFSET, y: DUPLICATE_OFFSET },
    });
  });
});
