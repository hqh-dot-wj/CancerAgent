<script setup lang="ts">
import { problemCode } from '@agent-platform/api-client';
import {
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElInputNumber,
  ElMessage,
  ElRadio,
  ElRadioGroup,
} from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type ConnectionTestOut,
  createTool,
  type OperationChoiceIn,
  testToolConnection,
  type ToolOut,
} from '@/api/tools';
import { toolProblemText } from '../problems';
import ToolWarnings from '../ToolWarnings.vue';
import ConnectionFields from './ConnectionFields.vue';
import OperationPickTable from './OperationPickTable.vue';
import ServerReadouts from './ServerReadouts.vue';
import {
  authOf,
  choicesOf,
  connectionKey,
  connectionReady,
  CREDENTIAL_MODES,
  emptyRegisterForm,
  hasErrors,
  newIdempotencyKey,
  noRegisterErrors,
  perBindingAllowed,
  registerErrors,
  registerPayload,
  TIMEOUT_SECONDS_DEFAULT,
  TIMEOUT_SECONDS_MAX,
  TIMEOUT_SECONDS_MIN,
  TOOL_DESCRIPTION_MAX_LENGTH,
  TOOL_NAME_MAX_LENGTH,
  unconfirmedCount,
} from './toolForm';

/**
 * 注册 MCP 服务（docs/design/toolhub-v1.md 3.3、12.3），两步在同一个对话框里：
 * 1. 连接：名称、说明、地址、认证、凭据范围、超时，点「连接」调连接测试（不落库）；失败时原因写在按钮下方。
 * 2. 操作：逐个选「启用」「有副作用」，点「注册」提交。服务端会再取一次列表，测试之后才变了的操作记为待复核。
 * 地址、认证改了，上次的连接结果作废，要重新连接；只改名称、说明、超时时「下一步」直接回到操作。
 * Idempotency-Key 在弹窗打开时生成一次，失败后重试、重复点击都用同一个。
 */
defineOptions({ name: 'ToolRegisterDialog' });

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  registered: [tool: ToolOut];
}>();

const NAME_DUPLICATE = 'TOOL_NAME_DUPLICATE';

const { t } = useI18n();
const form = ref(emptyRegisterForm());
const errors = reactive(noRegisterErrors());
const step = ref<'connect' | 'operations'>('connect');
const preview = shallowRef<ConnectionTestOut>();
const choices = ref<OperationChoiceIn[]>([]);
const connecting = ref(false);
const connectError = ref('');
const submitting = ref(false);
const submitError = ref('');
let idempotencyKey = '';
let controller: AbortController | undefined;

const ready = computed(() => form.value.name.trim() !== '' && connectionReady(form.value));
const unconfirmed = computed(() => unconfirmedCount(choices.value));

function reset(): void {
  controller?.abort();
  form.value = emptyRegisterForm();
  Object.assign(errors, noRegisterErrors());
  step.value = 'connect';
  preview.value = undefined;
  choices.value = [];
  connectError.value = '';
  submitError.value = '';
}

watch(
  visible,
  (open) => {
    if (open) {
      reset();
      idempotencyKey = newIdempotencyKey();
    } else {
      controller?.abort();
    }
  },
  { immediate: true },
);

// 地址、认证变了：上次的连接结果作废（还在连的也中止），字段下的错误也清掉
watch(
  () => connectionKey(form.value),
  () => {
    controller?.abort();
    preview.value = undefined;
    connectError.value = '';
    Object.assign(errors, { serverUrl: '', token: '', headers: '' });
  },
);

watch(
  () => form.value.authKind,
  (kind) => {
    if (!perBindingAllowed(kind)) {
      form.value.credentialMode = 'shared';
    }
  },
);

function validate(): boolean {
  Object.assign(errors, registerErrors(form.value));
  return !hasErrors(errors);
}

async function connect(): Promise<void> {
  if (!ready.value || connecting.value || !validate()) {
    return;
  }
  if (preview.value) {
    step.value = 'operations';
    return;
  }
  const current = new AbortController();
  controller = current;
  connecting.value = true;
  connectError.value = '';
  try {
    const body = { server_url: form.value.serverUrl.trim(), auth: authOf(form.value) };
    const result = await testToolConnection(body, current.signal);
    preview.value = result;
    choices.value = choicesOf(result.operations, choices.value);
    step.value = 'operations';
  } catch (error) {
    connectError.value = current.signal.aborted ? '' : toolProblemText(error);
  } finally {
    connecting.value = false;
  }
}

/** 重名挂到名称下（回到第一步）；连不上等其余错误写在「注册」旁边 */
function onSubmitError(error: unknown): void {
  if (problemCode(error) === NAME_DUPLICATE) {
    errors.name = toolProblemText(error);
    step.value = 'connect';
    return;
  }
  submitError.value = toolProblemText(error);
}

async function submit(): Promise<void> {
  if (!preview.value || submitting.value) {
    return;
  }
  submitting.value = true;
  submitError.value = '';
  try {
    const tool = await createTool(registerPayload(form.value, choices.value), idempotencyKey);
    ElMessage.success(t('tools.toast.registered'));
    visible.value = false;
    emit('registered', tool);
  } catch (error) {
    onSubmitError(error);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    class="tool-register"
    :title="t('tools.form.title')"
    width="760px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm
      v-show="step === 'connect'"
      class="tool-register__form"
      label-position="top"
      @submit.prevent="connect"
    >
      <ElFormItem :label="t('tools.form.name')" :error="errors.name" required>
        <ElInput
          v-model="form.name"
          name="name"
          autocomplete="off"
          :maxlength="TOOL_NAME_MAX_LENGTH"
          @input="errors.name = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('tools.form.description')" :error="errors.description">
        <ElInput
          v-model="form.description"
          name="description"
          type="textarea"
          :rows="2"
          :maxlength="TOOL_DESCRIPTION_MAX_LENGTH"
          @input="errors.description = ''"
        />
      </ElFormItem>
      <ConnectionFields
        v-model:server-url="form.serverUrl"
        v-model:auth-kind="form.authKind"
        v-model:token="form.token"
        v-model:headers="form.headers"
        :errors="errors"
      />
      <ElFormItem :label="t('tools.form.credentialMode')" required>
        <ElRadioGroup v-model="form.credentialMode" name="credential_mode">
          <ElRadio
            v-for="mode in CREDENTIAL_MODES"
            :key="mode"
            :value="mode"
            :disabled="mode === 'per_binding' && !perBindingAllowed(form.authKind)"
          >
            {{ t(`tools.form.credentialModes.${mode}`) }}
          </ElRadio>
        </ElRadioGroup>
      </ElFormItem>
      <ElFormItem :label="t('tools.form.timeout')" required>
        <ElInputNumber
          v-model="form.timeoutSeconds"
          name="timeout"
          :aria-label="t('tools.form.timeout')"
          :min="TIMEOUT_SECONDS_MIN"
          :max="TIMEOUT_SECONDS_MAX"
          :step="1"
          step-strictly
          :value-on-clear="TIMEOUT_SECONDS_DEFAULT"
          controls-position="right"
        >
          <template #suffix>{{ t('tools.form.seconds') }}</template>
        </ElInputNumber>
      </ElFormItem>
      <div class="tool-register__connect">
        <ElButton type="primary" native-type="submit" :disabled="!ready" :loading="connecting">
          {{ preview ? t('tools.form.next') : t('tools.form.connect') }}
        </ElButton>
        <p v-if="connectError" class="tool-register__error" role="alert">{{ connectError }}</p>
      </div>
    </ElForm>
    <div v-if="step === 'operations' && preview" class="tool-register__operations">
      <ServerReadouts :preview="preview" />
      <ToolWarnings :warnings="preview.warnings" />
      <OperationPickTable v-model="choices" :operations="preview.operations" />
    </div>
    <template #footer>
      <div class="tool-register__footer">
        <template v-if="step === 'operations'">
          <span v-if="submitError" class="tool-register__error" role="alert">
            {{ submitError }}
          </span>
          <span v-else-if="unconfirmed > 0" class="tool-register__hint">
            {{ t('tools.form.unconfirmedHint') }}
          </span>
          <ElButton @click="step = 'connect'">{{ t('tools.form.back') }}</ElButton>
          <ElButton type="primary" :loading="submitting" @click="submit">
            {{ t('tools.form.submit') }}
          </ElButton>
        </template>
        <ElButton v-else @click="visible = false">{{ t('common.cancel') }}</ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.tool-register {
  &__connect {
    display: flex;
    flex-direction: column;
    gap: 8px;
    align-items: flex-start;
  }

  &__error {
    margin: 0;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-danger);
  }

  &__operations {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }

  &__footer {
    display: flex;
    gap: 8px;
    align-items: center;
    justify-content: flex-end;
  }

  &__hint {
    margin-right: 4px;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-warning-dark-2);
  }

  &__footer &__error {
    flex: 1;
    text-align: left;
  }
}
</style>
