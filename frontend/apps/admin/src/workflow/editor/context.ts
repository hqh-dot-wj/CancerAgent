import { inject, provide, type InjectionKey, type Ref, type ShallowRef } from 'vue';
import type { LimitBounds } from '@/api/agents';
import type { GraphOp } from '../dsl/graph';
import type { Graph, GraphShape, Issue } from '../dsl/types';

/**
 * 草稿编辑器对外的部分（admin-agent-v1.md 第 3.2 节）。useDraftEditor 在详情页创建并 provide，
 * 编排页签、版本页签、调试面板、发布弹窗经 useDraftEditorContext 取用。这里是各组共用的契约，
 * 实现在 useDraftEditor.ts。
 */

/** 最近一次读到或保存成功的草稿；每次加载、保存成功都换一个新对象，watch 它就能知道刚存过 */
export interface DraftMeta {
  readonly revision: number;
  readonly etag: string;
  readonly shape: GraphShape;
  readonly issues: readonly Issue[];
  readonly hasUnpublishedChanges: boolean;
  /** 图上 limits 每项的可调范围，按智能体的类型取平台配置 */
  readonly limitBounds: LimitBounds;
}

/** 工具栏的保存状态；idle 是加载后还没改过 */
export type SaveStatus = 'idle' | 'saving' | 'saved' | 'failed';

export interface DraftEditor {
  /** 当前草稿图，每次修改换一个新对象（没变的节点沿用旧对象）；加载完之前为 null */
  readonly graph: Readonly<ShallowRef<Graph | null>>;
  readonly meta: Readonly<ShallowRef<DraftMeta | null>>;
  readonly loading: Readonly<Ref<boolean>>;
  /** 没有 edit，或草稿的版本、类型这里处理不了（DSL_VERSION_UNSUPPORTED、AGENT_KIND_MISMATCH） */
  readonly readonly: Readonly<Ref<boolean>>;
  /** 有还没保存上的修改 */
  readonly dirty: Readonly<Ref<boolean>>;
  readonly saveStatus: Readonly<Ref<SaveStatus>>;
  readonly canUndo: Readonly<Ref<boolean>>;
  readonly canRedo: Readonly<Ref<boolean>>;
  /** 当前显示的问题：showIssues 给的；没有时是 meta.issues */
  readonly issues: Readonly<Ref<readonly Issue[]>>;
  /** 本地改过、还没保存的字段（issues.ts 的 issueKey），它们的问题先灰显 */
  readonly staleFields: Readonly<Ref<ReadonlySet<string>>>;
  /** 工具栏的问题列表是否展开；showIssues 会把它置为 true */
  readonly issueListOpen: Ref<boolean>;
  /** 要定位的问题：详情页据此切到编排页签，表单滚动到字段并聚焦后调用 clearFocus */
  readonly focusRequest: Readonly<ShallowRef<Issue | null>>;
  /** 唯一的修改入口：执行操作、进历史、安排自动保存；只读时忽略 */
  apply(op: GraphOp): void;
  /** 立即保存并等它结束；和服务端一致时为 true，保存失败或冲突时为 false */
  flush(): Promise<boolean>;
  undo(): void;
  redo(): void;
  /** 丢掉本地修改，重新拉草稿，清空历史 */
  reload(): Promise<void>;
  /** 调试运行、发布拿到 412，flush 后重试仍是 412 时调用：弹出冲突对话框 */
  reportConflict(): void;
  /** 显示调试运行、发布时服务端返回的问题（400 GRAPH_INVALID）并展开问题列表；下次保存成功后换回保存的结果 */
  showIssues(issues: readonly Issue[]): void;
  requestFocus(issue: Issue): void;
  clearFocus(): void;
}

export const DRAFT_EDITOR_KEY: InjectionKey<DraftEditor> = Symbol('draftEditor');

export function provideDraftEditor(editor: DraftEditor): void {
  provide(DRAFT_EDITOR_KEY, editor);
}

export function useDraftEditorContext(): DraftEditor {
  const editor = inject(DRAFT_EDITOR_KEY, null);
  if (!editor) {
    throw new Error('useDraftEditorContext 要在详情页的 useDraftEditor 之下调用');
  }
  return editor;
}
