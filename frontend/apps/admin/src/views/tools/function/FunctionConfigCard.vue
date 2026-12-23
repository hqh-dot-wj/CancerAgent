<script setup lang="ts">
import { ElButton, ElForm, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type FunctionConfigOut, schemaIssues, updateFunctionConfig } from '@/api/toolFunctions';
import type { ToolOut } from '@/api/tools';
import { showToolProblem } from '../problems';
import ConfigFields from './ConfigFields.vue';
import {
  type ConfigDraft,
  type ConfigEdit,
  configDraftOf,
  configErrors,
  configIssueErrors,
  configItems,
  configPayload,
  withConfigEdit,
} from './configForm';

/**
 * 函数工具的配置卡片（executor-v1.md 10.4、11.3）：设置页签里代替 MCP 工具的连接卡片。
 * - 所有智能体共用（shared）的工具：按当前版本的 config_schema（还没发布时是草稿的）生成表单；「保存」整份
 *   替换非密钥的值、只改新填了的密钥（PUT /tools/{id}/function/config，带工具的 If-Match）；
 * - 每个智能体自带（per_binding）的工具没有工具级的配置，卡片里只有一句话。
 * 没有 tool.manage 时只读。工具重新拉回来时，表单没有改动才跟着换。保存成功后 emit changed。
 */
defineOptions({ name: 'FunctionConfigCard' });

const props = defineProps<{
  tool: ToolOut;
  editable: boolean;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const config = computed(() => props.tool.function?.config ?? null);
const perBinding = computed(() => props.tool.credential_mode === 'per_binding');
const items = computed(() => configItems(config.value?.config_schema));
const draft = ref<ConfigDraft>(draftOf(config.value));
const errors = ref<Record<string, string>>({});
const saving = ref(false);

function draftOf(current: FunctionConfigOut | null): ConfigDraft {
  return configDraftOf(configItems(current?.config_schema), current?.config);
}

/** 对着 base 改过没有：按要提交的内容比 */
function changedFrom(base: FunctionConfigOut | null, value: ConfigDraft): boolean {
  const shown = configItems(base?.config_schema);
  const key = (current: ConfigDraft) => JSON.stringify(configPayload(shown, current));
  return key(value) !== key(draftOf(base));
}

const dirty = computed(() => changedFrom(config.value, draft.value));

watch(config, (next, previous) => {
  if (!changedFrom(previous, draft.value)) {
    draft.value = draftOf(next);
    errors.value = {};
  }
});

function edit(change: ConfigEdit): void {
  draft.value = withConfigEdit(draft.value, change);
  if (errors.value[change.name]) {
    errors.value = { ...errors.value, [change.name]: '' };
  }
}

async function save(): Promise<void> {
  errors.value = configErrors(items.value, draft.value);
  if (saving.value || Object.keys(errors.value).length > 0) {
    return;
  }
  saving.value = true;
  try {
    const next = await updateFunctionConfig(props.tool, configPayload(items.value, draft.value));
    draft.value = draftOf(next.function?.config ?? null);
    ElMessage.success(t('tools.toast.saved'));
    emit('changed');
  } catch (error) {
    errors.value = configIssueErrors(schemaIssues(error)).byName;
    showToolProblem(error);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <section class="config-card">
    <h3 class="config-card__title">{{ t('tools.function.config.title') }}</h3>
    <p v-if="perBinding" class="config-card__text">{{ t('tools.function.config.perBinding') }}</p>
    <p v-else-if="items.length === 0" class="config-card__text">
      {{ t('tools.function.config.empty') }}
    </p>
    <ElForm v-else label-position="top" :disabled="!editable" @submit.prevent="save">
      <ConfigFields
        :draft="draft"
        :items="items"
        :hints="config?.secret_hints"
        :missing="config?.missing"
        :errors="errors"
        @edit="edit"
      />
      <div v-if="editable">
        <ElButton type="primary" native-type="submit" :loading="saving" :disabled="!dirty">
          {{ t('tools.function.config.save') }}
        </ElButton>
      </div>
    </ElForm>
  </section>
</template>

<style scoped lang="scss">
.config-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px 20px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 8px;

  &__title {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
    line-height: 1.5;
    color: var(--ap-text-primary);
  }

  &__text {
    margin: 0;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
