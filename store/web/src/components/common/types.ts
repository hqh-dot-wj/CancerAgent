import type { RouteLocationRaw } from 'vue-router';

/** StatusTag 的颜色：success 正常、warning 要留意、danger 异常、info 中性或停用、primary 进行中 */
export type StatusTone = 'success' | 'warning' | 'danger' | 'info' | 'primary';

/** 面包屑的上级，最后一级（当前页）由页面标题表达 */
export interface Crumb {
  label: string;
  to: RouteLocationRaw;
}
