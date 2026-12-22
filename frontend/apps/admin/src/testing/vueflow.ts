/**
 * 画布测试用的工具（只给 *.test.ts 用，admin-agent-v1.md 第 11.2 节）。
 * @xyflow/vue 要量真实的 DOM 才能画节点和连线，jsdom 缺的四样照官方测试文档补上
 * （https://vueflow.dev/learn/advanced/testing）：ResizeObserver、DOMMatrixReadOnly、
 * offsetWidth/offsetHeight（取内联样式的宽高，没写时为 1）、SVG 的 getBBox。
 * 只在画布的测试里调用 mockVueFlow()，不放进全局 setupFiles：改的是 HTMLElement 的原型，会影响别的测试。
 *
 * 挂载画布：给外层定 800×600（CANVAS_STYLE），provide STATIC_CANVAS 关掉拖动和平移（d3-drag 要真浏览器），
 * 节点表用 canvasRegistry(stubSpec(...)) 自己建，连线用 vi.waitFor 等它画出来。
 */
import { Document } from '@element-plus/icons-vue';
import type { InjectionKey } from 'vue';
import { handlesOf } from '@/workflow/dsl/nodeIo';
import type { NodeConfigOf, NodeType } from '@/workflow/dsl/types';
import {
  CANVAS_INTERACTION_KEY,
  type CanvasInteraction,
  NODE_REGISTRY_KEY,
} from '@/workflow/canvas/context';
import CardStub from '@/workflow/canvas/testing/CardStub';
import PanelStub from '@/workflow/canvas/testing/PanelStub';
import { createNodeRegistry, type NodeRegistry } from '@/workflow/nodes/registry';
import type { AnyNodeSpec, NodeSpec } from '@/workflow/nodes/spec';

/** 量到的尺寸取 offsetWidth/offsetHeight（见下面补的两个属性）；别的组件（Element Plus）也读这些字段 */
function entryOf(target: Element): ResizeObserverEntry {
  const width = target instanceof HTMLElement ? target.offsetWidth : 0;
  const height = target instanceof HTMLElement ? target.offsetHeight : 0;
  const size = [{ inlineSize: width, blockSize: height }];
  const rect = { x: 0, y: 0, top: 0, left: 0, width, height, right: width, bottom: height };
  return {
    target,
    contentRect: { ...rect, toJSON: () => rect },
    borderBoxSize: size,
    contentBoxSize: size,
    devicePixelContentBoxSize: size,
  };
}

/** observe 之后下一轮事件循环回调一次；回调前已经 unobserve、disconnect 的（组件卸载了）不再回调 */
class ResizeObserverStub implements ResizeObserver {
  private readonly callback: ResizeObserverCallback;
  private readonly observed = new Set<Element>();

  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
  }

  observe(target: Element): void {
    this.observed.add(target);
    setTimeout(() => {
      if (this.observed.has(target)) {
        this.callback([entryOf(target)], this);
      }
    }, 0);
  }

  unobserve(target: Element): void {
    this.observed.delete(target);
  }

  disconnect(): void {
    this.observed.clear();
  }
}

class DOMMatrixReadOnlyStub {
  readonly m22: number;

  constructor(transform?: string) {
    const scale = transform?.match(/scale\(([1-9.])\)/)?.[1];
    this.m22 = scale === undefined ? 1 : Number(scale);
  }
}

let installed = false;

/** 补上 jsdom 缺的 DOM 能力；同一个测试文件里调多次只装一次 */
export function mockVueFlow(): void {
  if (installed) {
    return;
  }
  installed = true;
  globalThis.ResizeObserver = ResizeObserverStub;
  globalThis.DOMMatrixReadOnly = DOMMatrixReadOnlyStub as unknown as typeof DOMMatrixReadOnly;
  Object.defineProperties(HTMLElement.prototype, {
    offsetHeight: {
      configurable: true,
      get(this: HTMLElement) {
        return Number.parseFloat(this.style.height) || 1;
      },
    },
    offsetWidth: {
      configurable: true,
      get(this: HTMLElement) {
        return Number.parseFloat(this.style.width) || 1;
      },
    },
  });
  Object.defineProperty(SVGElement.prototype, 'getBBox', {
    configurable: true,
    value: () => ({ x: 0, y: 0, width: 0, height: 0 }),
  });
}

/** 挂载画布时外层的大小 */
export const CANVAS_STYLE = 'width: 800px; height: 600px;';

/** mount 的 provide 选项里的一项：关掉拖动和平移 */
export const STATIC_CANVAS: readonly [InjectionKey<CanvasInteraction>, CanvasInteraction] = [
  CANVAS_INTERACTION_KEY,
  { nodesDraggable: false, panOnDrag: false },
];

/** mount 的 provide 选项里的一项：画布用这张节点表 */
export function canvasRegistry(
  specs: readonly AnyNodeSpec[],
): readonly [InjectionKey<NodeRegistry>, NodeRegistry] {
  return [NODE_REGISTRY_KEY, createNodeRegistry(specs)];
}

/**
 * 测试用的登记项：卡片、面板是 CardStub、PanelStub；出口和真的一样按 handlesOf 算
 * （条件分支是各分支的 id 加 else，由卡片逐个画 OutletRow）。
 */
export function stubSpec(type: NodeType, overrides: Partial<NodeSpec> = {}): AnyNodeSpec {
  const spec = {
    type,
    milestone: 'M2.1',
    icon: Document,
    idPrefix: type,
    kinds: ['chat', 'task'],
    allowInContainer: true,
    supportsErrorPolicy: false,
    defaultConfig: () => ({}),
    outlets: (config: NodeConfigOf<NodeType>) => handlesOf(type, config).map((id) => ({ id })),
    outputs: () => [],
    card: CardStub,
    panel: PanelStub,
    ...overrides,
  };
  // 测试里不按类型区分配置
  return spec as unknown as AnyNodeSpec;
}
