import { ElMessage } from 'element-plus';
import { reactive } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  deleteTool,
  disableTool,
  enableTool,
  listToolReferences,
  syncTool,
  type ToolListItem,
  type ToolReferenceOut,
  type ToolSyncOut,
} from '@/api/tools';
import { confirmThenRun } from '@/components/common/confirm';
import { showToolProblem } from '../problems';
import { agentsInUse } from '../toolStatus';

/** 列表项和详情都有这几个字段 */
export type ToolRef = Pick<ToolListItem, 'id' | 'name' | 'status'>;

type Translate = ReturnType<typeof useI18n>['t'];

interface ActionContext {
  t: Translate;
  /** 正在同步、启用或拉引用的工具 */
  busy: Set<string>;
  done: (toolId: string) => unknown;
}

async function track<T>(
  ctx: ActionContext,
  toolId: string,
  task: () => Promise<T>,
): Promise<T | undefined> {
  ctx.busy.add(toolId);
  try {
    return await task();
  } catch (error) {
    showToolProblem(error);
    return undefined;
  } finally {
    ctx.busy.delete(toolId);
  }
}

async function succeed(ctx: ActionContext, tool: ToolRef, toast: string): Promise<void> {
  ElMessage.success(toast);
  await ctx.done(tool.id);
}

function syncText(result: ToolSyncOut, t: Translate): string {
  const counts = {
    added: result.added.length,
    changed: result.changed.length,
    removed: result.removed.length,
  };
  const total = counts.added + counts.changed + counts.removed;
  return total === 0 ? t('tools.toast.syncedNoChange') : t('tools.toast.synced', counts);
}

/** 同步失败（连不上）时也重新拉：同步状态会变成失败 */
function sync(ctx: ActionContext, tool: ToolRef): Promise<unknown> {
  return track(ctx, tool.id, async () => {
    try {
      const result = await syncTool(tool.id);
      ElMessage.success(syncText(result, ctx.t));
    } finally {
      await ctx.done(tool.id);
    }
  });
}

function enable(ctx: ActionContext, tool: ToolRef): Promise<unknown> {
  return track(ctx, tool.id, async () => {
    await enableTool(tool.id);
    await succeed(ctx, tool, ctx.t('tools.toast.enabled'));
  });
}

/** 停用不检查引用（第 11 节），只在确认框里写受影响的智能体数 */
function disableMessage(references: readonly ToolReferenceOut[], t: Translate): string {
  const n = agentsInUse(references);
  return n > 0 ? t('tools.confirm.disableInUse', { n }) : t('tools.confirm.disablePlain');
}

async function disable(ctx: ActionContext, tool: ToolRef): Promise<void> {
  const references = await track(ctx, tool.id, () => listToolReferences(tool.id));
  if (!references) {
    return;
  }
  const { t } = ctx;
  const options = {
    title: t('tools.confirm.disableTitle', { name: tool.name }),
    message: disableMessage(references, t),
    confirmText: t('tools.actions.disable'),
    danger: true,
  };
  await confirmThenRun(
    options,
    async () => {
      await disableTool(tool.id);
      await succeed(ctx, tool, t('tools.toast.disabled'));
    },
    showToolProblem,
  );
}

/** 删除时连同绑定一起删：写出会删掉的绑定数 */
function deleteMessage(references: readonly ToolReferenceOut[], t: Translate): string {
  const n = references.length;
  return n > 0 ? t('tools.confirm.deleteWithBindings', { n }) : t('tools.confirm.deletePlain');
}

async function remove(ctx: ActionContext, tool: ToolRef): Promise<void> {
  const references = await track(ctx, tool.id, () => listToolReferences(tool.id));
  if (!references) {
    return;
  }
  const { t } = ctx;
  const inUse = agentsInUse(references);
  if (inUse > 0) {
    ElMessage.error(t('tools.confirm.deleteBlocked', { n: inUse }));
    return;
  }
  const options = {
    title: t('tools.confirm.deleteTitle', { name: tool.name }),
    message: deleteMessage(references, t),
    confirmText: t('tools.actions.delete'),
    danger: true,
  };
  await confirmThenRun(
    options,
    async () => {
      await deleteTool(tool.id);
      await succeed(ctx, tool, t('tools.toast.deleted'));
    },
    showToolProblem,
  );
}

/**
 * 工具的操作（列表行内、详情页头共用，都要 tool.manage）：同步、启用、停用、删除。
 * 停用、删除先拉引用（期间 busy 里有这个工具），确认框写受影响的智能体数、一起删掉的绑定数；
 * 当前线上版本还在用它的绑定时不能删，直接提示。成功后调 done（重新拉列表或详情）。
 */
export function useToolActions(done: (toolId: string) => unknown) {
  const { t } = useI18n();
  const ctx: ActionContext = { t, busy: reactive(new Set<string>()), done };

  return {
    busy: ctx.busy as ReadonlySet<string>,
    sync: (tool: ToolRef) => sync(ctx, tool),
    remove: (tool: ToolRef) => remove(ctx, tool),
    /** 停用的启用，其余的停用（已吊销的不出现这个按钮） */
    toggle: (tool: ToolRef) =>
      tool.status === 'disabled' ? enable(ctx, tool) : disable(ctx, tool),
  };
}
