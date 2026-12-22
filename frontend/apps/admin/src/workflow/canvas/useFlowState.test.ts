import type { NodeChange } from '@xyflow/vue';
import { describe, expect, it, vi } from 'vitest';
import { shallowRef } from 'vue';
import type { AnyNode, Graph } from '../dsl/types';
import { DEFAULT_CONTAINER_SIZE } from './layout';
import { useFlowState } from './useFlowState';

const WIDE = 640;
const TALL = 320;

function node(id: string, type: string, parentId: string | null = null): AnyNode {
  return { id, type, title: '', parent_id: parentId, error_policy: null } as AnyNode;
}

/** 循环 loop_1（layout 里没写宽高）里一个模板；stray 的 parent_id 指向的不是容器 */
function graphOf(): Graph {
  return {
    dsl_version: 1,
    kind: 'chat',
    nodes: [
      node('loop_1', 'loop'),
      node('tpl_in', 'template', 'loop_1'),
      node('stray', 'template', 'tpl_in'),
    ],
    edges: [],
    layout: { loop_1: { x: 40, y: 80 }, tpl_in: { x: 16, y: 64 }, stray: { x: 600, y: 0 } },
  } as Graph;
}

function setup() {
  const apply = vi.fn();
  const state = useFlowState({
    graph: shallowRef(graphOf()),
    issues: shallowRef([]),
    isContainer: (type) => type === 'loop',
    apply,
  });
  const flowNode = (id: string) => state.nodes.value.find((item) => item.id === id);
  return { state, apply, flowNode };
}

function resize(resizing: boolean): NodeChange {
  return {
    type: 'dimensions',
    id: 'loop_1',
    dimensions: { width: WIDE, height: TALL },
    resizing,
  };
}

describe('useFlowState', () => {
  it('sizes a container and keeps a stray child on the main graph', () => {
    const { flowNode } = setup();
    expect(flowNode('loop_1')).toMatchObject(DEFAULT_CONTAINER_SIZE);
    expect(flowNode('tpl_in')).toMatchObject({ parentId: 'loop_1', extent: 'parent' });
    expect(flowNode('stray')?.parentId).toBeUndefined();
  });

  it('resizes a container live, and writes the size into the layout when done', () => {
    const { state, apply, flowNode } = setup();
    state.onNodesChange([resize(true)]);
    expect(flowNode('loop_1')).toMatchObject({ width: WIDE, height: TALL });
    expect(apply).not.toHaveBeenCalled();
    state.onNodesChange([resize(false)]);
    expect(apply).toHaveBeenCalledWith({
      type: 'graph.layout',
      layout: expect.objectContaining({ loop_1: { x: 40, y: 80, width: WIDE, height: TALL } }),
    });
    // 草稿没变（apply 是假的）：调完就回到 layout 里的宽高
    expect(flowNode('loop_1')).toMatchObject(DEFAULT_CONTAINER_SIZE);
  });
});
