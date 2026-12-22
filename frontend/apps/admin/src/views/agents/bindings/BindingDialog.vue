<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElSwitch,
  vLoading,
} from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage, showProblem } from '@/api/problem';
import {
  createToolBinding,
  listToolOperations,
  type ToolBindingOut,
  type ToolOperationOut,
  type ToolUsableItem,
  updateToolBinding,
} from '@/api/toolBindings';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { newIdempotencyKey } from '@/views/agents/list/agentForm';
import BindingCredentialFields from './BindingCredentialFields.vue';
import {
  aliasValid,
  BINDING_ALIAS_MAX_LENGTH,
  bindingFormOf,
  bindingFormReady,
  createPayload,
  credentialShape,
  emptyBindingForm,
  emptyCredential,
  maskAlias,
  operationRows,
  updatePayload,
} from './bindingForm';
import BindingOperations from './BindingOperations.vue';
import BindingToolSelect from './BindingToolSelect.vue';

/**
 * 「添加工具」「编辑工具」（admin-agent-v1.md 第 4.4 节「工具绑定」，toolhub-v1.md 第 7、9.2 节）：
 * 先选工具，再勾启用的操作（GET /tools/{id}/operations）；别名可选，保存后不能改；「需要确认」只管没有副作用的操作；
 * 工具设成每个绑定自带凭据时按认证方式填凭据，编辑时显示脱敏提示，点「更换凭据」才填新的。
 * 新建的 Idempotency-Key 在打开时生成一次；别名重复挂到别名下，其余错误（含 409 TOOL_BINDING_IN_USE）
 * 按错误码文案显示在表单底部。
 */
defineOptions({ name: 'BindingDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  agentId: string;
  /** 编辑的绑定；添加时为 null */
  binding: ToolBindingOut | null;
}>();

const emit = defineEmits<{ saved: [binding: ToolBindingOut] }>();

const { t } = useI18n();
const form = reactive(emptyBindingForm());
const bindable = shallowRef<readonly ToolOperationOut[]>([]);
const operationsLoad = useLatestLoad({ onError: showProblem });
const aliasError = ref('');
const formError = ref('');
const submitting = ref(false);
let idempotencyKey = '';

const editing = computed(() => props.binding !== null);
const shape = computed(() => credentialShape(form.tool));
const rows = computed(() => operationRows(bindable.value, props.binding?.operations));
const ready = computed(() => bindingFormReady(form, editing.value));
const credentialShown = computed(() => !editing.value || form.replaceCredential);
const title = computed(() =>
  t(editing.value ? 'agentTools.dialog.editTitle' : 'agentTools.dialog.addTitle'),
);

watch(
  visible,
  (open) => {
    if (open) {
      start();
    }
  },
  { immediate: true },
);

function loadOperations(toolId: string): void {
  void operationsLoad.run(
    (signal) => listToolOperations(toolId, signal),
    (operations) => {
      bindable.value = operations;
    },
  );
}

function start(): void {
  idempotencyKey = newIdempotencyKey();
  Object.assign(form, props.binding ? bindingFormOf(props.binding) : emptyBindingForm());
  bindable.value = [];
  if (form.tool) {
    loadOperations(form.tool.id);
  }
}

function pickTool(tool: ToolUsableItem | null): void {
  Object.assign(form, { tool, operations: [], credential: emptyCredential() });
  bindable.value = [];
  if (tool) {
    loadOperations(tool.id);
  }
}

function setAlias(value: string): void {
  form.alias = maskAlias(value);
  aliasError.value = '';
}

function save(): Promise<ToolBindingOut> {
  return props.binding
    ? updateToolBinding(props.agentId, props.binding, updatePayload(form))
    : createToolBinding(props.agentId, createPayload(form), idempotencyKey);
}

async function submit(): Promise<void> {
  if (!ready.value || submitting.value) {
    return;
  }
  if (!aliasValid(form.alias)) {
    aliasError.value = t('agentTools.dialog.aliasInvalid');
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    const saved = await save();
    visible.value = false;
    emit('saved', saved);
  } catch (failure) {
    if (problemCode(failure) === 'BINDING_ALIAS_DUPLICATE') {
      aliasError.value = problemMessage(failure);
    } else {
      formError.value = problemMessage(failure);
    }
  } finally {
    submitting.value = false;
  }
}

function reset(): void {
  Object.assign(form, emptyBindingForm());
  bindable.value = [];
  aliasError.value = '';
  formError.value = '';
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="title"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
    @closed="reset"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('agentTools.dialog.tool')" required>
        <span v-if="editing" class="binding-dialog__tool">{{ form.tool?.name }}</span>
        <BindingToolSelect v-else :tool-id="form.tool?.id ?? ''" @pick="pickTool" />
      </ElFormItem>
      <ElFormItem v-if="form.tool" :label="t('agentTools.dialog.operations')" required>
        <div v-loading="operationsLoad.loading" class="binding-dialog__operations">
          <BindingOperations
            v-model="form.operations"
            :rows="rows"
            :require-confirmation="form.requireConfirmation"
          />
        </div>
      </ElFormItem>
      <ElFormItem :label="t('agentTools.dialog.alias')" :error="aliasError">
        <ElInput
          :model-value="form.alias"
          name="alias"
          autocomplete="off"
          :disabled="editing"
          :maxlength="BINDING_ALIAS_MAX_LENGTH"
          @update:model-value="setAlias"
        />
      </ElFormItem>
      <ElFormItem :label="t('agentTools.dialog.requireConfirmation')">
        <ElSwitch
          v-model="form.requireConfirmation"
          :aria-label="t('agentTools.dialog.requireConfirmation')"
        />
      </ElFormItem>
      <template v-if="shape">
        <ElFormItem v-if="!credentialShown" :label="t('agentTools.dialog.credential')">
          <div class="binding-dialog__credential">
            <span class="binding-dialog__hint">{{ binding?.credential.hint ?? '' }}</span>
            <ElButton link type="primary" @click="form.replaceCredential = true">
              {{ t('agentTools.dialog.replaceCredential') }}
            </ElButton>
          </div>
        </ElFormItem>
        <BindingCredentialFields v-else v-model="form.credential" :shape="shape" />
      </template>
      <ElAlert v-if="formError" type="error" :title="formError" :closable="false" show-icon />
      <HiddenSubmit />
    </ElForm>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
        {{ t('agentTools.dialog.save') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.binding-dialog {
  &__tool {
    color: var(--ap-text-primary);
  }

  &__operations {
    width: 100%;
    min-height: 32px;
  }

  &__credential {
    display: flex;
    gap: 12px;
    align-items: center;
  }

  &__hint {
    font-family: var(--el-font-family-mono, monospace);
    color: var(--ap-text-secondary);
  }
}
</style>
