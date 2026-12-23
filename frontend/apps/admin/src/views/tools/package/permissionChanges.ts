import type { PermissionChangeOut, PermissionDiffOut } from '@/api/store';

type Value = PermissionChangeOut['before'];
type Translate = (key: string, named?: Record<string, unknown>) => string;

const PERMISSIONS = 'toolPackage.permissions';

/** 一项权限变化要显示的文字；新增、去掉的没有前后两个值 */
export interface ChangeRow {
  readonly key: string;
  readonly kind: PermissionChangeOut['kind'];
  /** 域名、操作、配置项、依赖的名字；等级、时限这类没有 */
  readonly name: string;
  /** 新增、去掉；changed 用 before → after */
  readonly change: PermissionChangeOut['change'];
  readonly before: string;
  readonly after: string;
  readonly expanded: boolean;
}

/** before、after 写成字：时限和内存带单位，子进程和副作用写成短词，等级原样 */
function valueText(kind: PermissionChangeOut['kind'], value: Value, t: Translate): string {
  if (value === null) {
    return '';
  }
  switch (kind) {
    case 'timeout':
      return t(`${PERMISSIONS}.seconds`, { n: value });
    case 'memory':
      return t(`${PERMISSIONS}.megabytes`, { n: value });
    case 'subprocess':
      return t(`${PERMISSIONS}.${value === true ? 'allowed' : 'denied'}`);
    case 'action':
      return t(`${PERMISSIONS}.${value === true ? 'sideEffect' : 'noSideEffect'}`);
    default:
      return String(value);
  }
}

/** 权限变化的各行（store-v1.md 3.6）：扩大了权限的排在前面，其余按接口的顺序 */
export function changeRows(diff: PermissionDiffOut | null, t: Translate): ChangeRow[] {
  const rows = (diff?.changes ?? []).map((change) => ({
    key: `${change.kind}:${change.name ?? ''}`,
    kind: change.kind,
    name: change.name ?? '',
    change: change.change,
    before: valueText(change.kind, change.before, t),
    after: valueText(change.kind, change.after, t),
    expanded: change.expanded,
  }));
  return [...rows.filter((row) => row.expanded), ...rows.filter((row) => !row.expanded)];
}
