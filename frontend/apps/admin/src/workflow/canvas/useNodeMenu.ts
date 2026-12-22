import type { NodeMouseEvent } from '@xyflow/vue';
import { type Ref, shallowRef, type ShallowRef } from 'vue';
import type { Point } from '../dsl/structure';
import type { NodeMenuAction } from './menuActions';

/**
 * 节点右键菜单的开关：在右键的位置（相对画布根元素）打开；算出来一项都没有时不打开。
 * 节点上的右键总是拦下浏览器自己的菜单。选了一项先关菜单再执行。
 */

export interface OpenMenu {
  readonly nodeId: string;
  readonly position: Point;
  readonly actions: readonly NodeMenuAction[];
}

export interface NodeMenuOptions {
  readonly root: Readonly<Ref<HTMLElement | undefined>>;
  readonly actionsOf: (nodeId: string) => NodeMenuAction[];
  readonly run: (nodeId: string, action: NodeMenuAction) => void;
}

export interface NodeMenuState {
  readonly menu: Readonly<ShallowRef<OpenMenu | null>>;
  open(event: NodeMouseEvent): void;
  select(action: NodeMenuAction): void;
  close(): void;
}

function clientPoint(event: MouseEvent | TouchEvent): Point | null {
  if ('clientX' in event) {
    return { x: event.clientX, y: event.clientY };
  }
  const touch = event.touches[0];
  return touch ? { x: touch.clientX, y: touch.clientY } : null;
}

export function useNodeMenu(options: NodeMenuOptions): NodeMenuState {
  const menu = shallowRef<OpenMenu | null>(null);

  function open({ event, node }: NodeMouseEvent): void {
    event.preventDefault();
    const actions = options.actionsOf(node.id);
    const point = clientPoint(event);
    const rect = options.root.value?.getBoundingClientRect();
    if (actions.length === 0 || !point || !rect) {
      menu.value = null;
      return;
    }
    const position = { x: point.x - rect.left, y: point.y - rect.top };
    menu.value = { nodeId: node.id, position, actions };
  }

  function select(action: NodeMenuAction): void {
    const current = menu.value;
    menu.value = null;
    if (current) {
      options.run(current.nodeId, action);
    }
  }

  return {
    menu,
    open,
    select,
    close: () => {
      menu.value = null;
    },
  };
}
