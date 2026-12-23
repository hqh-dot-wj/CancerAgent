/**
 * 管理后台通用组件（F1 维护）。也可以直接按文件导入：@/components/common/CursorTable.vue。
 */
export { default as ConfirmAction } from './ConfirmAction.vue';
export { confirmed, confirmThenRun, type ConfirmOptions } from './confirm';
export { default as CursorTable } from './CursorTable.vue';
export { default as EmptyState } from './EmptyState.vue';
export { default as FilterBar } from './FilterBar.vue';
export { default as HiddenSubmit } from './HiddenSubmit.vue';
export { default as OnceSecretDialog } from './OnceSecretDialog.vue';
export { default as PageHeader } from './PageHeader.vue';
export { default as PlainText } from './PlainText.vue';
export { default as StatusTag } from './StatusTag.vue';
export { default as TagListInput } from './TagListInput.vue';
export { default as TrendChart } from './TrendChart.vue';
export type { TrendKind, TrendSeries } from './trendChart';
export type { StatusTone } from './types';
