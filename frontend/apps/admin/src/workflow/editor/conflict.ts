import {
  inject,
  type InjectionKey,
  provide,
  ref,
  type Ref,
  shallowRef,
  type ShallowRef,
} from 'vue';
import { type AgentOut, getAgent, getDraft } from '@/api/agents';
import { showProblem } from '@/api/problem';

/**
 * 草稿冲突（admin-agent-v1.md 第 3.2 节）：保存时 412，或调试、发布时 reportConflict。
 * 对话框写谁、什么时候改的（重新拉一次智能体，取 draft_updated_by、draft_updated_at），给两个选择：
 * - 载入最新：丢掉本地修改，重新拉草稿；
 * - 仍然保存：重新读一次 ETag，用本地的图覆盖对方的修改。
 * 状态由 useDraftEditor 创建并 provide，ConflictDialog 注入后渲染。
 */

export type DraftEditorUser = NonNullable<AgentOut['draft_updated_by']>;
export type ConflictChoice = 'reload' | 'overwrite';

export interface ConflictControl {
  readonly visible: Readonly<Ref<boolean>>;
  /** 最后保存草稿的人；还没取到、取不到或账号已删除时为 null */
  readonly savedBy: Readonly<ShallowRef<DraftEditorUser | null>>;
  /** 最后保存的时间；还没取到、取不到时为 null */
  readonly savedAt: Readonly<Ref<string | null>>;
  /** 正在执行的选择 */
  readonly busy: Readonly<Ref<ConflictChoice | null>>;
  /** 弹出对话框（已开着时只刷新谁、什么时候改的） */
  open(): void;
  loadLatest(): Promise<void>;
  overwrite(): Promise<void>;
}

export interface ConflictDeps {
  readonly agentId: string;
  /** 重新拉草稿、清空历史；成功为 true */
  reload(): Promise<boolean>;
  /** 用 etag 强行保存本地的图：成功为 null，失败返回错误 */
  overwrite(etag: string): Promise<unknown>;
  isConflict(error: unknown): boolean;
}

interface SavedBy {
  readonly user: ShallowRef<DraftEditorUser | null>;
  readonly at: Ref<string | null>;
  /** 只采纳最后一次拉到的 */
  ticket: number;
}

async function refreshSavedBy(agentId: string, saved: SavedBy): Promise<void> {
  saved.ticket += 1;
  const current = saved.ticket;
  try {
    const agent = await getAgent(agentId);
    if (current === saved.ticket) {
      saved.user.value = agent.draft_updated_by;
      saved.at.value = agent.draft_updated_at;
    }
  } catch {
    // 取不到时正文只写「草稿已在别处保存」
  }
}

/** 仍然保存：又是 412 时保存那边会再调 open，对话框留着并刷新正文；其余失败提示错误 */
async function overwriteLatest(deps: ConflictDeps): Promise<boolean> {
  try {
    const { etag } = await getDraft(deps.agentId);
    const error = await deps.overwrite(etag ?? '');
    if (error !== null && !deps.isConflict(error)) {
      showProblem(error);
    }
    return error === null;
  } catch (error) {
    showProblem(error);
    return false;
  }
}

export function createConflict(deps: ConflictDeps): ConflictControl {
  const visible = ref(false);
  const busy = ref<ConflictChoice | null>(null);
  const saved: SavedBy = { user: shallowRef(null), at: ref(null), ticket: 0 };

  function open(): void {
    if (!visible.value) {
      saved.user.value = null;
      saved.at.value = null;
    }
    visible.value = true;
    void refreshSavedBy(deps.agentId, saved);
  }

  async function choose(choice: ConflictChoice, action: () => Promise<boolean>): Promise<void> {
    if (busy.value) {
      return;
    }
    busy.value = choice;
    try {
      if (await action()) {
        visible.value = false;
      }
    } finally {
      busy.value = null;
    }
  }

  return {
    visible,
    savedBy: saved.user,
    savedAt: saved.at,
    busy,
    open,
    loadLatest: () => choose('reload', deps.reload),
    overwrite: () => choose('overwrite', () => overwriteLatest(deps)),
  };
}

const CONFLICT_KEY: InjectionKey<ConflictControl> = Symbol('admin:agent-draft-conflict');

export function provideConflict(control: ConflictControl): void {
  provide(CONFLICT_KEY, control);
}

/** 没有真的编辑器（只有授权页签、测试里换成了假编辑器）时为 null，对话框什么都不渲染 */
export function useConflict(): ConflictControl | null {
  return inject(CONFLICT_KEY, null);
}
