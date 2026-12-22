import { problemCode } from '@agent-platform/api-client';
import { computed, onScopeDispose, type Ref, shallowRef, watch } from 'vue';
import { getDraft } from '@/api/agents';
import { showProblem } from '@/api/problem';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { Issue } from '../dsl/types';
import { createSaveScheduler } from './autosave';
import { createConflict, provideConflict } from './conflict';
import { provideDraftEditor, type DraftEditor } from './context';
import { createDraftChanges, type DraftChanges } from './draftChanges';
import { createDraftSaver, isConflict, UNSUPPORTED_DRAFT_CODES } from './draftSaver';
import { createDraftState, type DraftState, resetDraft } from './draftState';
import { useLeaveGuard } from './leaveGuard';

export interface DraftEditorOptions {
  /** 有 view 才加载草稿；只有 manage_any 的人不加载 */
  readonly canView: Readonly<Ref<boolean>>;
  /** 没有 edit 时只读 */
  readonly canEdit: Readonly<Ref<boolean>>;
}

interface EditorParts {
  readonly state: DraftState;
  readonly changes: DraftChanges;
  readonly readonly: Readonly<Ref<boolean>>;
  readonly loading: Readonly<Ref<boolean>>;
  flush(): Promise<boolean>;
  reload(): Promise<boolean>;
  reportConflict(): void;
}

function showIssues(state: DraftState, issues: readonly Issue[]): void {
  state.shown.value = issues;
  state.issueListOpen.value = true;
}

/** 加载失败：草稿本身这里处理不了时转为只读；都提示错误 */
function onLoadError(state: DraftState, error: unknown): void {
  const code = problemCode(error);
  if (code !== undefined && UNSUPPORTED_DRAFT_CODES.has(code)) {
    state.unsupported.value = true;
  }
  showProblem(error);
}

function buildEditor(parts: EditorParts): DraftEditor {
  const { state, changes } = parts;
  const focusRequest = shallowRef<Issue | null>(null);
  return {
    graph: state.graph,
    meta: state.meta,
    loading: parts.loading,
    readonly: parts.readonly,
    dirty: state.dirty,
    saveStatus: state.saveStatus,
    canUndo: changes.canUndo,
    canRedo: changes.canRedo,
    issues: computed(() => state.shown.value ?? state.meta.value?.issues ?? []),
    staleFields: state.staleFields,
    issueListOpen: state.issueListOpen,
    focusRequest,
    apply: changes.apply,
    flush: parts.flush,
    undo: changes.undo,
    redo: changes.redo,
    reload: async () => {
      await parts.reload();
    },
    reportConflict: parts.reportConflict,
    showIssues: (issues) => showIssues(state, issues),
    requestFocus: (issue) => {
      focusRequest.value = issue;
    },
    clearFocus: () => {
      focusRequest.value = null;
    },
  };
}

/**
 * 在详情页的 setup 里调用：创建草稿编辑器并 provide 给下面的页签和弹窗（admin-agent-v1.md 第 3.2 节），
 * 注册离开路由前的保存和 beforeunload。详情页按智能体 id 重新挂载，换智能体时不复用。
 * 同时 provide 冲突对话框的状态，详情页在编辑器之下挂一个 ConflictDialog。
 */
export function useDraftEditor(agentId: string, options: DraftEditorOptions): DraftEditor {
  const state = createDraftState(agentId);
  const readonly = computed(
    () => !options.canEdit.value || state.unsupported.value || state.gone.value,
  );
  const conflict = createConflict({
    agentId,
    reload: () => reload(),
    overwrite: (etag) => saver.overwrite(etag),
    isConflict,
  });
  const saver = createDraftSaver(state, {
    readonly: () => readonly.value,
    conflicted: () => conflict.visible.value,
    onConflict: conflict.open,
    onRejected: (issues) => showIssues(state, issues),
  });
  const scheduler = createSaveScheduler(() => void saver.save());
  const changes = createDraftChanges(state, { readonly, onChange: scheduler.touch });
  const load = useLatestLoad({ onError: (error) => onLoadError(state, error) });

  async function reload(): Promise<boolean> {
    scheduler.cancel();
    // 等正在发的保存回来再读，读到的才是最新的 ETag
    await saver.settle();
    await load.run(
      (signal) => getDraft(agentId, signal),
      ({ data, etag }) => {
        scheduler.cancel();
        resetDraft(state, data, etag);
        changes.clearHistory();
      },
    );
    return !load.failed;
  }

  async function flush(): Promise<boolean> {
    scheduler.cancel();
    return saver.flush();
  }

  const loading = computed(() => load.loading);
  const parts = { state, changes, readonly, loading, flush, reload };
  const editor = buildEditor({ ...parts, reportConflict: conflict.open });
  provideDraftEditor(editor);
  provideConflict(conflict);
  bindLifecycle(parts, options.canView);
  onScopeDispose(scheduler.cancel);
  return editor;
}

/**
 * 有 view 时加载；离开路由、页面隐藏、关闭页面前保存（leaveGuard.ts）；
 * 卸载（换智能体时详情页按 id 重建工作区）前还有没存的修改，照样发出去，不等结果。
 */
function bindLifecycle(
  parts: Omit<EditorParts, 'reportConflict'>,
  canView: Readonly<Ref<boolean>>,
): void {
  const { state } = parts;
  // 智能体已被删除的不算：存不上了
  const unsaved = (): boolean => state.dirty.value && !state.gone.value;
  useLeaveGuard({ unsaved, flush: parts.flush });
  watch(
    canView,
    (allowed) => {
      if (allowed && state.meta.value === null && !parts.loading.value) {
        void parts.reload();
      }
    },
    { immediate: true },
  );
  onScopeDispose(() => {
    if (unsaved()) {
      void parts.flush();
    }
  });
}
