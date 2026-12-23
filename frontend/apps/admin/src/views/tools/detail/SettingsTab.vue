<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { problemCode } from '@agent-platform/api-client';
import {
  ElButton,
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
import { type CredentialMode, listToolReferences, type ToolOut, updateTool } from '@/api/tools';
import { confirmed } from '@/components/common/confirm';
import {
  CREDENTIAL_MODES,
  perBindingAllowed,
  TIMEOUT_SECONDS_MIN,
  TOOL_DESCRIPTION_MAX_LENGTH,
  TOOL_NAME_MAX_LENGTH,
} from '../list/toolForm';
import { configItems } from '../function/configForm';
import FunctionConfigCard from '../function/FunctionConfigCard.vue';
import { useTimeoutLimit } from '../package/useTimeoutLimit';
import { showToolProblem, toolProblemText } from '../problems';
import { agentsBound } from '../toolStatus';
import ConnectionCard from './ConnectionCard.vue';
import {
  MAX_CONCURRENCY_MAX,
  MAX_CONCURRENCY_MIN,
  RATE_LIMIT_MAX,
  RATE_LIMIT_MIN,
  settingsErrors,
  settingsFormOf,
  settingsPatch,
} from './settingsForm';

/**
 * 设置页签（toolhub-v1.md 9.2、12.4，executor-v1.md 11.3，store-v1.md 7.1、7.6）：名称、说明、凭据范围、超时、
 * 并发上限、限流，下面是连接卡片。函数工具换成配置卡片，凭据范围管的是配置和密钥填在工具上还是各绑定上；
 * 从仓库装的函数包、技能也这样，只是配置单独有页签，超时不能超过包声明的。
 * 「保存」只提交改了的字段（带 If-Match，412 是被别人改过）；改凭据范围要先确认：改成共用会清掉各绑定自带的
 * 凭据（填配置的工具是密钥），改成自带时写出受影响的智能体数（填配置的只在有必填项时）。没有 tool.manage 时只读。
 */
defineOptions({ name: 'ToolSettingsTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const NAME_DUPLICATE = 'TOOL_NAME_DUPLICATE';

const { t } = useI18n();
const { has } = useCan();
const editable = computed(() => has('tool.manage'));
/** 表单是对着它改的；保存成功或没有改动时跟着最新的工具走 */
const baseline = shallowRef(props.tool);
const form = ref(settingsFormOf(props.tool));
const errors = reactive({ name: '', description: '' });
const saving = ref(false);
const patch = computed(() => settingsPatch(form.value, baseline.value));
const fromStore = computed(() => props.tool.source === 'store');
/** 函数工具、技能填的是配置；MCP 工具带的是凭据，认证方式是 none 时没有可以自带的 */
const configurable = computed(() => props.tool.type !== 'mcp');
const perBindingOk = computed(() => configurable.value || perBindingAllowed(props.tool.auth.kind));
const timeoutMax = useTimeoutLimit(() => props.tool);
const dirty = computed(() => Object.keys(patch.value).length > 0);
const canSave = computed(() => editable.value && dirty.value && form.value.name.trim() !== '');

function resetTo(tool: ToolOut): void {
  baseline.value = tool;
  form.value = settingsFormOf(tool);
  Object.assign(errors, { name: '', description: '' });
}

watch(
  () => props.tool,
  (tool) => {
    if (!dirty.value) {
      resetTo(tool);
    }
  },
);

/** 改成每个智能体自带：MCP 工具的绑定都要补凭据；填配置的工具，绑定只在有必填项时要补 */
function perBindingConfirm(n: number): { message: string; danger: boolean } {
  if (!configurable.value) {
    return n > 0
      ? { message: t('tools.settings.toPerBindingInUse', { n }), danger: true }
      : { message: t('tools.settings.toPerBindingPlain'), danger: false };
  }
  const { package: pkg, function: fn } = props.tool;
  const schema = (pkg?.config ?? fn?.config)?.config_schema;
  const required = configItems(schema).some((item) => item.required);
  return n > 0 && required
    ? { message: t('tools.settings.toPerBindingFunctionInUse', { n }), danger: true }
    : { message: t('tools.settings.toPerBindingFunctionPlain'), danger: false };
}

async function confirmMode(mode: CredentialMode): Promise<boolean> {
  if (mode === 'shared') {
    return confirmed({
      title: t('tools.settings.toSharedTitle'),
      message: t(
        configurable.value
          ? 'tools.settings.toSharedFunctionConfirm'
          : 'tools.settings.toSharedConfirm',
      ),
      confirmText: t('common.confirm'),
      danger: true,
    });
  }
  const n = agentsBound(await listToolReferences(props.tool.id));
  return confirmed({
    title: t('tools.settings.toPerBindingTitle'),
    confirmText: t('common.confirm'),
    ...perBindingConfirm(n),
  });
}

function onSaveError(error: unknown): void {
  if (problemCode(error) === NAME_DUPLICATE) {
    errors.name = toolProblemText(error);
    return;
  }
  showToolProblem(error);
}

async function save(): Promise<void> {
  Object.assign(errors, settingsErrors(form.value));
  if (!canSave.value || saving.value || errors.name || errors.description) {
    return;
  }
  const body = patch.value;
  saving.value = true;
  try {
    if (body.credential_mode && !(await confirmMode(body.credential_mode))) {
      return;
    }
    resetTo(await updateTool(baseline.value, body));
    ElMessage.success(t('tools.toast.saved'));
    emit('changed');
  } catch (error) {
    onSaveError(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <div class="tool-settings">
    <ElForm
      class="tool-settings__form"
      label-position="top"
      :disabled="!editable"
      @submit.prevent="save"
    >
      <ElFormItem :label="t('tools.settings.name')" :error="errors.name" required>
        <ElInput
          v-model="form.name"
          name="name"
          autocomplete="off"
          :maxlength="TOOL_NAME_MAX_LENGTH"
          @input="errors.name = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('tools.settings.description')" :error="errors.description">
        <ElInput
          v-model="form.description"
          name="description"
          type="textarea"
          :rows="2"
          :maxlength="TOOL_DESCRIPTION_MAX_LENGTH"
          @input="errors.description = ''"
        />
      </ElFormItem>
      <ElFormItem :label="t('tools.settings.credentialMode')">
        <ElRadioGroup v-model="form.credentialMode" name="credential_mode">
          <ElRadio
            v-for="mode in CREDENTIAL_MODES"
            :key="mode"
            :value="mode"
            :disabled="mode === 'per_binding' && !perBindingOk"
          >
            {{ t(`tools.form.credentialModes.${mode}`) }}
          </ElRadio>
        </ElRadioGroup>
      </ElFormItem>
      <div class="tool-settings__numbers">
        <ElFormItem :label="t('tools.settings.timeout')">
          <ElInputNumber
            v-model="form.timeoutSeconds"
            name="timeout"
            :aria-label="t('tools.settings.timeout')"
            :min="TIMEOUT_SECONDS_MIN"
            :max="timeoutMax"
            step-strictly
            :value-on-clear="TIMEOUT_SECONDS_MIN"
            controls-position="right"
          >
            <template #suffix>{{ t('tools.form.seconds') }}</template>
          </ElInputNumber>
        </ElFormItem>
        <ElFormItem :label="t('tools.settings.maxConcurrency')">
          <ElInputNumber
            v-model="form.maxConcurrency"
            name="max_concurrency"
            :aria-label="t('tools.settings.maxConcurrency')"
            :min="MAX_CONCURRENCY_MIN"
            :max="MAX_CONCURRENCY_MAX"
            step-strictly
            :value-on-clear="MAX_CONCURRENCY_MIN"
            controls-position="right"
          />
        </ElFormItem>
        <ElFormItem :label="t('tools.settings.rateLimit')">
          <ElInputNumber
            v-model="form.rateLimit"
            name="rate_limit"
            :aria-label="t('tools.settings.rateLimit')"
            :min="RATE_LIMIT_MIN"
            :max="RATE_LIMIT_MAX"
            step-strictly
            :value-on-clear="RATE_LIMIT_MIN"
            controls-position="right"
          >
            <template #suffix>{{ t('tools.settings.perMinute') }}</template>
          </ElInputNumber>
        </ElFormItem>
      </div>
      <div v-if="editable">
        <ElButton type="primary" native-type="submit" :loading="saving" :disabled="!canSave">
          {{ t('tools.settings.save') }}
        </ElButton>
      </div>
    </ElForm>
    <template v-if="!fromStore">
      <FunctionConfigCard
        v-if="configurable"
        :tool="tool"
        :editable="editable"
        @changed="emit('changed')"
      />
      <ConnectionCard v-else :tool="tool" :editable="editable" @changed="emit('changed')" />
    </template>
  </div>
</template>

<style scoped lang="scss">
.tool-settings {
  display: flex;
  flex-direction: column;
  gap: 24px;
  max-width: 760px;

  &__numbers {
    display: flex;
    flex-wrap: wrap;
    gap: 0 24px;
  }
}
</style>
