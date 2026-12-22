/**
 * 按问题定位字段（admin-agent-v1.md 第 4.6 节「点一行……滚动到 path 对应的字段并聚焦」）。
 * IssueFormItem 在字段的根元素上写节点 id 和 JSON Pointer；表单、面板的 focusField 按它们找元素，
 * 先展开字段所在的折叠面板（ElCollapseItem 上写 data-collapse），再滚动、聚焦。
 */

export const ISSUE_NODE_ATTR = 'data-issue-node';
export const ISSUE_PATH_ATTR = 'data-issue-path';
export const COLLAPSE_ATTR = 'data-collapse';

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

/** 字段所在的折叠面板名，由内到外 */
export function collapsesAround(field: HTMLElement): string[] {
  const names: string[] = [];
  let item = field.closest<HTMLElement>(`[${COLLAPSE_ATTR}]`);
  while (item) {
    names.push(item.getAttribute(COLLAPSE_ATTR) ?? '');
    item = item.parentElement?.closest<HTMLElement>(`[${COLLAPSE_ATTR}]`) ?? null;
  }
  return names;
}

/** 滚到字段并聚焦里面的控件；jsdom 没有 scrollIntoView */
export function revealField(field: HTMLElement): void {
  if (typeof field.scrollIntoView === 'function') {
    field.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }
  focusTarget(field)?.focus({ preventScroll: true });
}
