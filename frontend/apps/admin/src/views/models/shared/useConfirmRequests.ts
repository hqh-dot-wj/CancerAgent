import { ElMessage } from 'element-plus';
import { reactive } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ReferenceOut, ReferencesOut } from '@/api/modelHub';
import { showProblem } from '@/api/problem';
import type { LoadTask } from '@/composables/useLatestLoad';
import type { ConfirmRequest } from './confirmRequest';
import { useReferenceText } from './useReferenceText';

/**
 * 停用、删除确认框的统一写法（docs/design/model-hub-v2.md 第 7.3 节）：标题「停用「名称」」，
 * 成功后提示「已停用」「已删除」并调 done（重新拉列表）。说明文字由各资源给。
 */

interface RequestOptions {
  name: string;
  /** 先拉引用；不传时不拉 */
  references?: LoadTask<ReferencesOut>;
  /** 停用、删除本身 */
  action: () => Promise<unknown>;
  /** 成功以后（如重新拉列表） */
  done: () => unknown;
}

export interface DisableOptions extends RequestOptions {
  /** 有引用时的说明；refs 是「2 个知识库、1 条路由」 */
  inUse?: (refs: string, items: readonly ReferenceOut[]) => string;
  /** 没有引用时的说明 */
  plain: string;
}

export interface DeleteOptions extends RequestOptions {
  /** 没有引用时的说明，默认「删除后不能恢复。」 */
  plain?: string;
}

export function useConfirmRequests() {
  const { t } = useI18n();
  const text = useReferenceText();

  function runner(options: RequestOptions, toast: string): () => Promise<void> {
    return async () => {
      await options.action();
      ElMessage.success(t(toast));
      await options.done();
    };
  }

  function disableRequest(options: DisableOptions): ConfirmRequest {
    const { inUse } = options;
    return {
      title: t('models.confirm.disableTitle', { name: options.name }),
      confirmText: t('models.actions.disable'),
      references: options.references,
      message: (items) =>
        inUse && items.length > 0 ? inUse(text.summary(items), items) : options.plain,
      run: runner(options, 'models.toast.disabled'),
    };
  }

  /** 有引用时不给确认按钮，只列出引用 */
  function deleteRequest(options: DeleteOptions): ConfirmRequest {
    const plain = options.plain ?? t('models.confirm.deleteIrreversible');
    return {
      title: t('models.confirm.deleteTitle', { name: options.name }),
      confirmText: t('models.actions.delete'),
      danger: true,
      blockWhenReferenced: true,
      references: options.references,
      message: (items) =>
        items.length > 0 ? t('models.confirm.deleteInUse', { refs: text.summary(items) }) : plain,
      run: runner(options, 'models.toast.deleted'),
    };
  }

  /** 两句话连起来（英文中间要空格） */
  function sentences(first: string, second: string): string {
    return t('models.confirm.then', { first, second });
  }

  return { ...text, disableRequest, deleteRequest, sentences };
}

/** 行内操作（启用、测试、检查）的加载状态：按 id 记，失败时弹出错误提示 */
export function useBusy() {
  const busy = reactive(new Set<string>());

  async function track(id: string, task: () => Promise<unknown>): Promise<void> {
    busy.add(id);
    try {
      await task();
    } catch (error) {
      showProblem(error);
    } finally {
      busy.delete(id);
    }
  }

  return { busy, track };
}
