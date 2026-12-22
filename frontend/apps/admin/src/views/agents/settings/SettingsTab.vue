<script setup lang="ts">
import { ElButton, ElForm, ElFormItem, ElInput, ElMessage } from 'element-plus';
import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { updateAgent } from '@/api/agents';
import { showProblem } from '@/api/problem';
import {
  AGENT_DESCRIPTION_MAX_LENGTH,
  AGENT_NAME_MAX_LENGTH,
  type AgentTextForm,
  agentTextErrors,
  hasTextErrors,
  kindKey,
  noTextErrors,
  settingsPatch,
} from '../list/agentForm';
import { agentAllows, type AgentTabProps } from '../tabs';

/**
 * 设置页签（要 edit）：名称、描述，类型只读（admin-agent-v1.md 第 7 节）。
 * 「保存」只提交改过的字段（PATCH），成功后 emit('changed')，详情页重新拉智能体。
 * 有没保存的改动时，别处刷新了智能体（发布、回滚）也不覆盖表单。
 */
defineOptions({ name: 'AgentSettingsTab' });

const props = defineProps<AgentTabProps>();

const emit = defineEmits<{ changed: [] }>();

function formOf(agent: AgentTabProps['agent']): AgentTextForm {
  return { name: agent.name, description: agent.description };
}

const { t } = useI18n();
/** 表单是对着它改的；保存成功或没有改动时跟着最新的智能体走 */
const baseline = shallowRef(props.agent);
const form = reactive(formOf(props.agent));
const errors = reactive(noTextErrors());
const saving = ref(false);

const editable = computed(() => agentAllows(props.agent, 'edit'));
const patch = computed(() => settingsPatch(form, baseline.value));
const dirty = computed(() => Object.keys(patch.value).length > 0);
const canSave = computed(() => editable.value && dirty.value && form.name.trim() !== '');

function resetTo(agent: AgentTabProps['agent']): void {
  baseline.value = agent;
  Object.assign(form, formOf(agent));
  Object.assign(errors, noTextErrors());
}

watch(
  () => props.agent,
  (agent) => {
    if (!dirty.value) {
      resetTo(agent);
    }
  },
);

async function save(): Promise<void> {
  if (!canSave.value || saving.value) {
    return;
  }
  Object.assign(errors, agentTextErrors(form));
  if (hasTextErrors(errors)) {
    return;
  }
  saving.value = true;
  try {
    resetTo(await updateAgent(props.agent.id, patch.value));
    ElMessage.success(t('agents.settings.saved'));
    emit('changed');
  } catch (error) {
    showProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <ElForm class="agent-settings" label-position="top" :disabled="!editable" @submit.prevent="save">
    <ElFormItem :label="t('agents.fields.name')" :error="errors.name" required>
      <ElInput
        v-model="form.name"
        name="name"
        autocomplete="off"
        :maxlength="AGENT_NAME_MAX_LENGTH"
        @input="errors.name = ''"
      />
    </ElFormItem>
    <ElFormItem :label="t('agents.fields.description')" :error="errors.description">
      <ElInput
        v-model="form.description"
        name="description"
        type="textarea"
        :rows="3"
        :maxlength="AGENT_DESCRIPTION_MAX_LENGTH"
        @input="errors.description = ''"
      />
    </ElFormItem>
    <ElFormItem :label="t('agents.fields.kind')">
      <span class="agent-settings__kind">{{ t(kindKey(agent.kind)) }}</span>
    </ElFormItem>
    <div v-if="editable" class="agent-settings__actions">
      <ElButton type="primary" native-type="submit" :loading="saving" :disabled="!canSave">
        {{ t('agents.settings.save') }}
      </ElButton>
    </div>
  </ElForm>
</template>

<style scoped lang="scss">
.agent-settings {
  max-width: 640px;

  &__kind {
    color: var(--ap-text-primary);
  }

  &__actions {
    display: flex;
    gap: 8px;
    align-items: center;
  }
}
</style>
