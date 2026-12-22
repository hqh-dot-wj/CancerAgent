import { nextTick } from 'vue';

/**
 * 按问题定位字段（admin-agent-v1.md 第 4.6 节「点一行……滚动到 path 对应的字段并聚焦」）。
 * IssueFormItem 在字段的根元素上写节点 id 和 JSON Pointer；表单、面板的 focusField 按它们找元素，
 * 先展开字段所在的折叠面板（ElCollapseItem 上写 data-collapse），再滚动、聚焦。
 * 折叠面板用 FieldCollapse：它在 data-collapse 元素上听 EXPAND_EVENT，收到就展开，
 * 所以定位的一方（简单表单、画布的配置面板）不用知道面板里有哪些折叠面板，调 focusFieldIn 即可。
 */

export const ISSUE_NODE_ATTR = 'data-issue-node';
export const ISSUE_PATH_ATTR = 'data-issue-path';
export const COLLAPSE_ATTR = 'data-collapse';
/** 派发在 data-collapse 元素上：FieldCollapse 收到就展开 */
export const EXPAND_EVENT = 'field-expand';

const FOCUSABLE = [
  'input:not([disabled]):not([type="hidden"])',
  'textarea:not([disabled])',
  '[contenteditable="true"]',
  'button:not([disabled])',
].join(', ');

/** 最短对到 /config/x、/limits/x：再短就算不上对到了字段 */
const MIN_SEGMENTS = 2;

/**
 * 找 path 对应的字段：先精确找，找不到时逐级去掉末段（/config/inputs/2/name → /config/inputs/2 →
 * /config/inputs）。整张图的问题 nodeId 为 null，对应的字段写空串。path 为空时找不到。
 */
export function findFieldElement(
  root: ParentNode,
  nodeId: string | null,
  path: string | null,
): HTMLElement | null {
  if (!path) {
    return null;
  }
  const node = nodeId ?? '';
  const byPath = new Map<string, HTMLElement>();
  for (const element of root.querySelectorAll<HTMLElement>(`[${ISSUE_PATH_ATTR}]`)) {
    if (element.getAttribute(ISSUE_NODE_ATTR) === node) {
      byPath.set(element.getAttribute(ISSUE_PATH_ATTR) ?? '', element);
    }
  }
  const segments = path.split('/').slice(1);
  for (let size = segments.length; size >= MIN_SEGMENTS; size -= 1) {
    const found = byPath.get(`/${segments.slice(0, size).join('/')}`);
    if (found) {
      return found;
    }
  }
  return null;
}

/** 字段里第一个能聚焦的控件；只读时没有 */
export function focusTarget(field: HTMLElement): HTMLElement | null {
  return field.querySelector<HTMLElement>(FOCUSABLE);
}

/** 滚到字段并聚焦里面的控件；jsdom 没有 scrollIntoView */
export function revealField(field: HTMLElement): void {
  if (typeof field.scrollIntoView === 'function') {
    field.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  focusTarget(field)?.focus({ preventScroll: true });
}

/** 展开字段外面的每一层折叠面板（由内到外）：在各层 data-collapse 元素上派发 EXPAND_EVENT */
export function expandAround(field: HTMLElement): void {
  let item = field.closest<HTMLElement>(`[${COLLAPSE_ATTR}]`);
  while (item) {
    item.dispatchEvent(new CustomEvent(EXPAND_EVENT));
    item = item.parentElement?.closest<HTMLElement>(`[${COLLAPSE_ATTR}]`) ?? null;
  }
}

/**
 * 在 root 里定位问题对应的字段：展开外层的折叠面板，等界面更新后滚过去并聚焦。
 * root 里没有这个字段时返回 false（调用方据此把问题留在顶部或打开问题列表）。
 */
export function focusFieldIn(
  root: ParentNode | null | undefined,
  nodeId: string | null,
  path: string | null,
): boolean {
  const field = root ? findFieldElement(root, nodeId, path) : null;
  if (!field) {
    return false;
  }
  expandAround(field);
  void nextTick(() => revealField(field));
  return true;
}
