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
  TIMEOUT_SECONDS_MAX,
  TIMEOUT_SECONDS_MIN,
  TOOL_DESCRIPTION_MAX_LENGTH,
  TOOL_NAME_MAX_LENGTH,
} from '../list/toolForm';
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
 * 设置页签（toolhub-v1.md 9.2、12.4）：名称、说明、凭据范围、超时、并发上限、限流，下面是连接卡片。
 * 「保存」只提交改了的字段（带 If-Match，412 是被别人改过）；改凭据范围要先确认：改成共用会清掉各绑定自带的
 * 凭据，改成自带时写出受影响的智能体数。没有 tool.manage 时只读。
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

async function confirmMode(mode: CredentialMode): Promise<boolean> {
  if (mode === 'shared') {
    return confirmed({
      title: t('tools.settings.toSharedTitle'),
      message: t('tools.settings.toSharedConfirm'),
      confirmText: t('common.confirm'),
      danger: true,
    });
  }
  const n = agentsBound(await listToolReferences(props.tool.id));
  return confirmed({
    title: t('tools.settings.toPerBindingTitle'),
    message:
      n > 0 ? t('tools.settings.toPerBindingInUse', { n }) : t('tools.settings.toPerBindingPlain'),
    confirmText: t('common.confirm'),
    danger: n > 0,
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
            :disabled="mode === 'per_binding' && !perBindingAllowed(tool.auth.kind)"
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
            :max="TIMEOUT_SECONDS_MAX"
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
    <ConnectionCard :tool="tool" :editable="editable" @changed="emit('changed')" />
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
