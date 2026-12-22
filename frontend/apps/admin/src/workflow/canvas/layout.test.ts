import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import type { AnyNode, Graph, GraphLayout } from '../dsl/types';
import {
  arrangeLayout,
  centeredAt,
  CONTAINER_HEADER,
  CONTAINER_MIN_SIZE,
  CONTAINER_PADDING,
  DEFAULT_CONTAINER_SIZE,
  DEFAULT_NODE_SIZE,
  fillLayout,
  GRID,
  overlaps,
  PLACE_OFFSET_X,
  placeBeside,
  type Rect,
} from './layout';

/** 排版不看类型：都用模板节点；parent_id 指向的要是迭代、循环才算放在容器里 */
function node(id: string, parentId: string | null = null): AnyNode {
  return { id, type: 'template', title: '', parent_id: parentId, error_policy: null };
}

function loopNode(id: string): AnyNode {
  return { id, type: 'loop', title: '', parent_id: null, error_policy: null };
}

const sizeOf = () => DEFAULT_NODE_SIZE;

/** 节点占的地方：没写宽高的是默认尺寸 */
function rectOf(layout: GraphLayout, id: string): Rect {
  const position = layout[id];
  if (!position) {
    throw new Error(`${id} 没有位置`);
  }
  return {
    x: position.x,
    y: position.y,
    width: position.width ?? DEFAULT_NODE_SIZE.width,
    height: position.height ?? DEFAULT_NODE_SIZE.height,
  };
}

function rectsOf(layout: GraphLayout, ids: readonly string[]): Rect[] {
  return ids.map((id) => rectOf(layout, id));
}

function noOverlap(rects: readonly Rect[]): boolean {
  return rects.every((a, i) => rects.every((b, j) => i === j || !overlaps(a, b)));
}

/** 开始分出两支，各接一个模板，再汇到结束：同一层有两个节点 */
const BRANCHING: Graph = {
  dsl_version: 1,
  kind: 'task',
  nodes: [node('start'), node('t1'), node('t2'), node('end')],
  edges: [
    { source: 'start', source_handle: 'out', target: 't1' },
    { source: 'start', source_handle: 'out', target: 't2' },
    { source: 't1', source_handle: 'out', target: 'end' },
    { source: 't2', source_handle: 'out', target: 'end' },
  ],
  layout: {},
};

describe('arrangeLayout', () => {
  it('lays the flow out left to right without overlaps, on the grid', () => {
    const layout = arrangeLayout(BRANCHING, sizeOf);
    const rects = rectsOf(layout, ['start', 't1', 't2', 'end']);
    expect(noOverlap(rects)).toBe(true);
    expect(rectOf(layout, 'start').x).toBeLessThan(rectOf(layout, 't1').x);
    expect(rectOf(layout, 't1').x).toBeLessThan(rectOf(layout, 'end').x);
    expect(rects.every((rect) => rect.x % GRID === 0 && rect.y % GRID === 0)).toBe(true);
  });

  it('lays out the inside of a container first and grows the container around it', () => {
    const graph: Graph = {
      dsl_version: 1,
      kind: 'task',
      nodes: [node('start'), loopNode('loop'), node('a', 'loop'), node('b', 'loop')],
      edges: [
        { source: 'start', source_handle: 'out', target: 'loop' },
        { source: 'loop', source_handle: 'body', target: 'a' },
        { source: 'a', source_handle: 'out', target: 'b' },
      ],
      layout: {},
    };
    const layout = arrangeLayout(graph, sizeOf);
    const inner = rectsOf(layout, ['a', 'b']);
    expect(noOverlap(inner)).toBe(true);
    expect(rectOf(layout, 'a').x).toBeGreaterThanOrEqual(CONTAINER_PADDING);
    expect(rectOf(layout, 'a').y).toBeGreaterThanOrEqual(CONTAINER_HEADER);
    // 子节点的位置相对容器：容器的宽高包住它们
    const loop = rectOf(layout, 'loop');
    for (const child of inner) {
      expect(loop.width).toBeGreaterThanOrEqual(child.x + child.width);
      expect(loop.height).toBeGreaterThanOrEqual(child.y + child.height);
    }
    expect(noOverlap(rectsOf(layout, ['start', 'loop']))).toBe(true);
  });

  it('keeps the size of an empty container, and lays out a stray parent on the main graph', () => {
    const graph: Graph = {
      dsl_version: 1,
      kind: 'task',
      nodes: [node('start'), loopNode('empty'), node('stray', 'start')],
      edges: [
        { source: 'start', source_handle: 'out', target: 'empty' },
        { source: 'empty', source_handle: 'out', target: 'stray' },
      ],
      layout: { empty: { x: 0, y: 0, width: 640, height: 320 } },
    };
    // 画布量到的容器尺寸就是 layout 里的宽高
    const big = { width: 640, height: 320 };
    const layout = arrangeLayout(graph, (id) => (id === 'empty' ? big : DEFAULT_NODE_SIZE));
    expect(layout.empty).toMatchObject(big);
    // parent_id 指向的不是容器：和别的节点一起在主图上排，不会和开始节点叠在一起
    expect(noOverlap(rectsOf(layout, ['start', 'empty', 'stray']))).toBe(true);
    expect(rectOf(layout, 'stray').x).toBeGreaterThan(rectOf(layout, 'start').x);
  });

  it('uses the measured sizes', () => {
    const tall = { width: 240, height: 400 };
    const layout = arrangeLayout(BRANCHING, (id) => (id === 't1' ? tall : DEFAULT_NODE_SIZE));
    const t1 = { ...rectOf(layout, 't1'), ...tall };
    expect(overlaps(t1, rectOf(layout, 't2'))).toBe(false);
  });
});

describe('fillLayout', () => {
  it('keeps a complete layout as is', () => {
    const graph = {
      ...sampleGraph('chat'),
      layout: { start: { x: 0, y: 0 }, agent: { x: 280, y: 0 }, answer: { x: 560, y: 0 } },
    };
    expect(fillLayout(graph, sizeOf)).toBe(graph.layout);
  });

  it('places every node when the layout is empty', () => {
    const layout = fillLayout(sampleGraph('chat'), sizeOf);
    expect(Object.keys(layout).sort()).toEqual(['agent', 'answer', 'start']);
    expect(noOverlap(rectsOf(layout, ['start', 'agent', 'answer']))).toBe(true);
  });

  it('places the missing nodes without covering the placed ones', () => {
    const agent = rectOf(arrangeLayout(sampleGraph('chat'), sizeOf), 'agent');
    // 已有的 start 正好占着 agent 本来会排到的位置
    const graph = { ...sampleGraph('chat'), layout: { start: { x: agent.x, y: agent.y } } };
    const layout = fillLayout(graph, sizeOf);
    expect(layout.start).toEqual(graph.layout.start);
    expect(noOverlap(rectsOf(layout, ['start', 'agent', 'answer']))).toBe(true);
  });
});

describe('container sizes', () => {
  it('fits one default node inside the smallest container, and starts bigger', () => {
    expect(CONTAINER_MIN_SIZE.width).toBe(DEFAULT_NODE_SIZE.width + CONTAINER_PADDING * 2);
    expect(CONTAINER_MIN_SIZE.height).toBe(
      CONTAINER_HEADER + DEFAULT_NODE_SIZE.height + CONTAINER_PADDING,
    );
    expect(DEFAULT_CONTAINER_SIZE.width).toBeGreaterThan(CONTAINER_MIN_SIZE.width);
    expect(DEFAULT_CONTAINER_SIZE.height).toBeGreaterThan(CONTAINER_MIN_SIZE.height);
    expect(DEFAULT_CONTAINER_SIZE.width % GRID).toBe(0);
    expect(DEFAULT_CONTAINER_SIZE.height % GRID).toBe(0);
  });
});

describe('placement', () => {
  it('puts a node 280px to the right of its source', () => {
    expect(placeBeside({ x: 0, y: 32 }, DEFAULT_NODE_SIZE, [])).toEqual({
      x: PLACE_OFFSET_X,
      y: 32,
    });
  });

  it('moves down past the nodes it would cover', () => {
    const taken: Rect[] = [
      { x: PLACE_OFFSET_X, y: 0, ...DEFAULT_NODE_SIZE },
      { x: PLACE_OFFSET_X, y: 128, width: 240, height: 300 },
    ];
    const point = placeBeside({ x: 0, y: 0 }, DEFAULT_NODE_SIZE, taken);
    expect(point.x).toBe(PLACE_OFFSET_X);
    expect(taken.some((rect) => overlaps({ ...point, ...DEFAULT_NODE_SIZE }, rect))).toBe(false);
    expect(point.y % GRID).toBe(0);
  });

  it('centres a dropped node on the drop point, on the grid', () => {
    expect(centeredAt({ x: 300, y: 200 }, DEFAULT_NODE_SIZE)).toEqual({ x: 176, y: 160 });
  });
});
