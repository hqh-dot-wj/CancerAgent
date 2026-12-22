import { ElMessage } from 'element-plus';
import { reactive, type Ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { listToolOperations, type ToolOperationOut } from '@/api/toolBindings';
import {
  type CatalogOperationOut,
  listToolCatalog,
  type OperationUpdateIn,
  updateToolOperation,
} from '@/api/tools';
import { confirmThenRun } from '@/components/common/confirm';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { showToolProblem } from '../problems';

/** 操作页签的一行：目录项里界面用到的字段 */
export type OperationRow = Pick<
  CatalogOperationOut,
  | 'operation'
  | 'title'
  | 'description'
  | 'input_schema'
  | 'output_schema'
  | 'side_effect'
  | 'review_status'
  | 'enabled'
  | 'warnings'
>;

/** 只有 tool.read 的人看不到目录，用可调用操作的列表：都是复核过、启用着的 */
export function readerRow(op: ToolOperationOut): OperationRow {
  return {
    operation: op.operation,
    title: op.title,
    description: op.description,
    input_schema: op.input_schema,
    output_schema: op.output_schema,
    side_effect: op.side_effect,
    review_status: 'approved',
    enabled: true,
    warnings: [],
  };
}

function loadRows(
  toolId: string,
  manageable: boolean,
  signal: AbortSignal,
): Promise<OperationRow[]> {
  return manageable
    ? listToolCatalog(toolId, signal)
    : listToolOperations(toolId, signal).then((ops) => ops.map(readerRow));
}

/**
 * 操作页签的数据与开关（toolhub-v1.md 12.4）：有 tool.manage 时取目录（全部操作），否则取可调用的操作。
 * 「有副作用」从有改成没有、要先确认（调用前不再询问用户）；「启用」直接改。改完用响应替换那一行。
 */
export function useOperations(toolId: () => string, manageable: Readonly<Ref<boolean>>) {
  const { t } = useI18n();
  const rows = shallowRef<OperationRow[]>([]);
  const load = useLatestLoad();
  /** 正在改的操作名 */
  const saving = reactive(new Set<string>());

  function reload(): Promise<void> {
    const id = toolId();
    return load.run(
      (signal) => loadRows(id, manageable.value, signal),
      (next) => (rows.value = next),
    );
  }

  function replace(updated: OperationRow): void {
    rows.value = rows.value.map((row) => (row.operation === updated.operation ? updated : row));
  }

  async function patch(name: string, body: OperationUpdateIn): Promise<void> {
    saving.add(name);
    try {
      replace(await updateToolOperation(toolId(), name, body));
      ElMessage.success(t('tools.toast.saved'));
    } finally {
      saving.delete(name);
    }
  }

  async function setEnabled(row: OperationRow, enabled: boolean): Promise<void> {
    try {
      await patch(row.operation, { enabled });
    } catch (error) {
      showToolProblem(error);
    }
  }

  async function setSideEffect(row: OperationRow, sideEffect: boolean): Promise<void> {
    if (sideEffect) {
      await patch(row.operation, { side_effect: true }).catch(showToolProblem);
      return;
    }
    const options = {
      title: t('tools.operations.noSideEffectTitle'),
      message: t('tools.operations.noSideEffectConfirm', { name: row.operation }),
      confirmText: t('common.confirm'),
    };
    await confirmThenRun(
      options,
      () => patch(row.operation, { side_effect: false }),
      showToolProblem,
    );
  }

  watch([toolId, manageable], () => void reload(), { immediate: true });

  return {
    rows,
    load,
    saving: saving as ReadonlySet<string>,
    reload,
    replace,
    setEnabled,
    setSideEffect,
  };
}
