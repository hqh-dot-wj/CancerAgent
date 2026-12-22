import { computed, ref, watch } from 'vue';
import type { FieldDecl } from '@/workflow/dsl/types';
import { type InputValues, syncValues } from './inputForm';
import type { DebugSession } from './useDebugSession';

/**
 * 调试表单的值（对话型的「输入」区、任务型的表单）：开始节点的输入改了就按声明补齐、清理；
 * 改了值就清掉上次 RUN_INPUT_INVALID 的标红。formProblem 是对不上具体字段、写在按钮旁边的那种。
 */
export function useInputValues(fields: () => readonly FieldDecl[], session: DebugSession) {
  const values = ref<InputValues>({});
  watch(
    fields,
    (next) => {
      values.value = syncValues(next, values.value);
    },
    { immediate: true },
  );
  watch(values, () => session.clearInputProblem());

  function setValue(name: string, value: unknown): void {
    values.value = { ...values.value, [name]: value };
  }

  const formProblem = computed(() => {
    const problem = session.inputProblem;
    if (!problem || fields().some((field) => field.name === problem.field)) {
      return '';
    }
    return problem.message;
  });

  return { values, setValue, formProblem };
}
