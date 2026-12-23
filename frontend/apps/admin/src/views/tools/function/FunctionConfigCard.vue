<script setup lang="ts">
import { ElButton, ElForm, ElMessage } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type FunctionConfigOut, schemaIssues, updateFunctionConfig } from '@/api/toolFunctions';
import { updatePackageConfig } from '@/api/packages';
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
  rebasedDraft,
  withConfigEdit,
} from './configForm';

/**
 * 工具级的配置（executor-v1.md 10.4、11.3，store-v1.md 7.6）：函数工具在设置页签里代替 MCP 工具的连接
 * 卡片；从仓库装的工具单独占一个页签，用 plain 去掉标题和边框。
 * - 所有智能体共用（shared）的工具：按当前版本的 config_schema（还没发布时是草稿的）生成表单；「保存」整份
 *   替换非密钥的值、只改新填了的密钥（两种工具的接口不同，都带工具的 If-Match）；
 * - 每个智能体自带（per_binding）的工具没有工具级的配置，只有一句话。
 * 没有 tool.manage 时只读。工具重新拉回来时表单跟着换，改过、还没保存的项留着。保存成功后 emit changed。
 */
defineOptions({ name: 'FunctionConfigCard' });

const props = withDefaults(
  defineProps<{
    tool: ToolOut;
    editable: boolean;
    plain?: boolean;
  }>(),
  { plain: false },
);

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const config = computed(() => configOf(props.tool));
const perBinding = computed(() => props.tool.credential_mode === 'per_binding');
const items = computed(() => configItems(config.value?.config_schema));
const draft = ref<ConfigDraft>(draftOf(config.value));
const errors = ref<Record<string, string>>({});
const saving = ref(false);

function configOf(tool: ToolOut): FunctionConfigOut | null {
  return (tool.package ? tool.package.config : tool.function?.config) ?? null;
}

function draftOf(current: FunctionConfigOut | null): ConfigDraft {
  return configDraftOf(configItems(current?.config_schema), current?.config);
}

/** 对着 base 改过没有：按要提交的内容比 */
function changedFrom(base: FunctionConfigOut | null, value: ConfigDraft): boolean {
  const shown = configItems(base?.config_schema);
  const key = (current: ConfigDraft) => JSON.stringify(configPayload(shown, current));
  return key(value) !== key(draftOf(base));
}

/** 有必填的开关没存过：看着是「关」，不用先拨一下也能存 */
const unset = computed(() =>
  items.value.some((item) => item.kind === 'boolean' && config.value?.missing.includes(item.name)),
);
const dirty = computed(() => unset.value || changedFrom(config.value, draft.value));

watch(config, (next, previous) => {
  if (!changedFrom(previous, draft.value)) {
    errors.value = {};
  }
  draft.value = rebasedDraft(items.value, next?.config, draft.value, draftOf(previous));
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
  const update = props.tool.package ? updatePackageConfig : updateFunctionConfig;
  saving.value = true;
  try {
    const next = await update(props.tool, configPayload(items.value, draft.value));
    draft.value = draftOf(configOf(next));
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
  <section class="config-card" :class="{ 'is-plain': plain }">
    <h3 v-if="!plain" class="config-card__title">{{ t('tools.function.config.title') }}</h3>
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

  &.is-plain {
    padding: 0;
    border: none;
  }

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
