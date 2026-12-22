/**
 * 节点卡片、配置面板测试共用的挂载与查找（只给 *.test.ts 用）。
 * 外面包一层，提供页面会给的上下文：使用权模型目录（provideTargetCatalog：测试里要
 * vi.mock('@/api/modelHub') 的 listUsableModels、listUsableRoutes）、问题来源（provideIssueSource）、
 * 卡片取节点名的图（provideCardGraph）。
 */
import { EditorView } from '@codemirror/view';
import { type Component, computed, defineComponent, h, markRaw, type PropType } from 'vue';
import type { UsableModelOut } from '@/api/modelHub';
import { provideTargetCatalog } from '@/components/model';
import { flush, mount, type Mounted, typeInto } from '@/testing';
import type { AnyNode, Graph, Issue } from '../dsl/types';
import { provideIssueSource } from '../editor/issues';
import { provideCardGraph } from './cardGraph';

const NodeHost = defineComponent({
  name: 'NodeHost',
  inheritAttrs: false,
  props: {
    component: { type: Object as PropType<Component>, required: true },
    issues: { type: Array as PropType<readonly Issue[]>, default: () => [] },
    cardGraph: { type: Object as PropType<Graph | null>, default: null },
  },
  setup(props, { attrs }) {
    provideTargetCatalog();
    provideIssueSource({ issues: computed(() => props.issues) });
    provideCardGraph(() => props.cardGraph);
    return () => h(props.component, attrs);
  },
});

export interface HostProps {
  /** 显示在字段下的问题 */
  issues?: readonly Issue[];
  /** 卡片取节点名用的图 */
  cardGraph?: Graph | null;
}

/** 挂载卡片或面板；props 原样传给它（面板要 graph、node、disabled、onApply） */
export function mountNode<P extends object>(
  component: Component,
  props: P & HostProps,
): Mounted<P & HostProps & { component: Component }> {
  return mount(NodeHost, { component: markRaw(component), ...props });
}

/** 一张图：给定的节点，按顺序连成一串（第一个是开始节点） */
export function chainGraph(kind: Graph['kind'], nodes: readonly AnyNode[]): Graph {
  const edges = nodes.slice(1).map((node, index) => ({
    source: nodes[index]?.id ?? '',
    source_handle: 'out',
    target: node.id,
  }));
  return { dsl_version: 1, kind, conversation_variables: [], nodes: [...nodes], edges, layout: {} };
}

/** 字段的根元素（IssueFormItem 上写的节点 id 和 JSON Pointer） */
export function fieldOf(nodeId: string, path: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(
    `[data-issue-node="${nodeId}"][data-issue-path="${path}"]`,
  );
}

/** 字段下显示的问题 */
export function fieldError(nodeId: string, path: string): string {
  return fieldOf(nodeId, path)?.querySelector('.el-form-item__error')?.textContent?.trim() ?? '';
}

export function inputOf(label: string): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
}

/** 打开下拉，点选文字为 option 的一项 */
export async function choose(label: string, option: string): Promise<void> {
  const select = inputOf(label);
  select?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(select?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  items.find((item) => item.textContent?.trim() === option)?.click();
  await flush();
}

/** 在字段里的模板编辑器开头输入 */
export function typeTemplate(nodeId: string, path: string, text: string): void {
  const dom = fieldOf(nodeId, path)?.querySelector<HTMLElement>('.cm-editor');
  const view = dom ? EditorView.findFromDOM(dom) : null;
  view?.dispatch({ changes: { from: 0, insert: text }, userEvent: 'input.type' });
}

/** 数字框输入后提交（数字框听 change） */
export function changeNumber(label: string, value: string): void {
  const target = inputOf(label);
  if (target) {
    typeInto(target, value);
    target.dispatchEvent(new Event('change', { bubbles: true }));
  }
}

/**
 * 变量选择打开着的弹层：按触发器的 aria-describedby 找（只在打开时有）。VariableSelect 的弹层只在打开时渲染，
 * 但模板编辑器的选择器一直在 DOM 里，所以不能直接在 document 里找选项。没打开时为 null。
 */
function variablePopup(trigger: HTMLElement | null | undefined): HTMLElement | null {
  const id = trigger?.getAttribute('aria-describedby');
  return id ? document.getElementById(id) : null;
}

/** 点开字段里的变量选择（已经开着时不再点，再点会关上），返回列出的变量 */
export async function openVariables(nodeId: string, path: string): Promise<HTMLElement[]> {
  const trigger = fieldOf(nodeId, path)?.querySelector<HTMLElement>('.variable-select__trigger');
  if (!variablePopup(trigger)) {
    trigger?.click();
    await flush();
  }
  const popup = variablePopup(trigger);
  return [...(popup?.querySelectorAll<HTMLElement>('.variable-picker__item') ?? [])];
}

/** 列出的变量名 */
export function variableNames(items: readonly HTMLElement[]): string[] {
  return items.map((item) => item.querySelector('.variable-picker__name')?.textContent ?? '');
}

/** 点开字段里的变量选择，选名字为 name 的变量 */
export async function pickVariable(nodeId: string, path: string, name: string): Promise<void> {
  const items = await openVariables(nodeId, path);
  items.find((item) => item.querySelector('.variable-picker__name')?.textContent === name)?.click();
  await flush();
}

/** 字段里的控件是否全都不可用（只读） */
export function allDisabled(root: HTMLElement): boolean {
  const controls = [...root.querySelectorAll<HTMLInputElement>('input, textarea, button')];
  const editors = [...root.querySelectorAll('.cm-content')];
  return (
    controls.every((control) => control.disabled) &&
    editors.every((editor) => editor.getAttribute('contenteditable') === 'false')
  );
}

/** jsdom 没有排版：CodeMirror 量尺寸时要用到 Range 的这两个方法 */
export function stubLayout(): void {
  const empty = { x: 0, y: 0, width: 0, height: 0, top: 0, right: 0, bottom: 0, left: 0 };
  Range.prototype.getBoundingClientRect = () => ({ ...empty, toJSON: () => empty });
  Range.prototype.getClientRects = () =>
    Object.assign([], { item: () => null }) as unknown as DOMRectList;
}

/** vi.fn() 最后一次收到的第一个参数 */
export function lastCall(fn: { mock: { calls: readonly (readonly unknown[])[] } }): unknown {
  return fn.mock.calls.at(-1)?.[0];
}

/** 使用权目录里的一个对话模型：显示名「名<id>」，模型名「m-<id>」 */
export function usableModel(id: string): UsableModelOut {
  return {
    id,
    category: 'llm',
    status: 'enabled',
    display_name: `名${id}`,
    model_name: `m-${id}`,
    capabilities: ['text'],
    vision_upgrade_model_id: null,
  } as UsableModelOut;
}
