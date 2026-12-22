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
  type Placement,
} from './insert';
import { DEFAULT_NODE_SIZE, PLACE_OFFSET_X } from './layout';

const template = stubSpec('template', { defaultConfig: () => ({ template: '' }) });
const end = stubSpec('end', { singleton: true });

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
    expect(op.type === 'node.add' && op.position.x).toBe(PLACE_OFFSET_X);
    expect(op.type === 'node.add' && op.position.y).toBeGreaterThanOrEqual(
      DEFAULT_NODE_SIZE.height,
    );
  });

  it('puts the node into the container for its body outlet', () => {
    const op = insertAfterOp(
      GRAPH,
      { source: sourceOf('agent'), outletId: 'body' },
      template,
      placement,
    );
    expect(op).toMatchObject({ node: { parent_id: 'agent' }, edge: { source_handle: 'body' } });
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
