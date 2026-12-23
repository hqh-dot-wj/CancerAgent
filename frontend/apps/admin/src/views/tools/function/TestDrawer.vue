<script setup lang="ts">
import {
  ElButton,
  ElDrawer,
  ElForm,
  ElFormItem,
  ElRadioButton,
  ElRadioGroup,
  vLoading,
} from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import {
  type FunctionDraftOut,
  type FunctionTestIn,
  type FunctionTestOut,
  type FunctionTestTarget,
  type FunctionVersionOut,
  getFunctionVersion,
  schemaIssues,
  testFunction,
} from '@/api/toolFunctions';
import type { ToolOut } from '@/api/tools';
import CodeEditor from '@/components/code/CodeEditor.vue';
import type { CodeMark } from '@/components/code/issueMarks';
import { useLatestLoad } from '@/composables/useLatestLoad';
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
import { issueText, parseJsonObject, SCHEMA_MAX_LENGTH } from './functionForm';
import type { FunctionContent } from './publishDiff';
import TestResult from './TestResult.vue';
import { argumentMarks, initialArguments } from './testRun';

/**
 * 试运行（executor-v1.md 10.6、11.3）：抽屉。选草稿或当前版本（还没发布过时只有草稿）；参数是 JSON，按那份
 * input_schema 给初值，改过就不再跟着换。有 config_schema 时下面是配置项：初值是工具级的值（每个智能体自带的
 * 工具没有），密钥留空就用工具级的；填的只用于这一次，不保存。「运行」旁边写明会真实执行。
 * 被拒（参数、配置不合 schema）时问题标在参数编辑器和配置项上。打开前页签已经保存了草稿。
 */
defineOptions({ name: 'FunctionTestDrawer' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  tool: ToolOut;
  draft: FunctionDraftOut;
}>();

const { t } = useI18n();
const target = ref<FunctionTestTarget>('draft');
const version = shallowRef<FunctionVersionOut | null>(null);
const versionLoad = useLatestLoad({ onError: showToolProblem });
const argumentsText = ref('{}');
const argumentsTouched = ref(false);
const marks = shallowRef<CodeMark[]>([]);
const config = ref<ConfigDraft>(configDraftOf([]));
const configIssues = ref<Record<string, string>>({});
const otherIssues = shallowRef<string[]>([]);
const result = shallowRef<FunctionTestOut | null>(null);
const runLoad = useLatestLoad({ onError: onRunError });

const currentVersionId = computed(() => props.tool.function?.current_version_id ?? null);
const content = computed<FunctionContent | null>(() =>
  target.value === 'current' ? version.value : props.draft,
);
const items = computed(() => configItems(content.value?.config_schema));
const toolConfig = computed(() =>
  props.tool.credential_mode === 'shared' ? (props.tool.function?.config ?? null) : null,
);
const argumentsError = computed(() => marks.value.map((mark) => issueText(mark)).join('；'));

function clearIssues(): void {
  marks.value = [];
  configIssues.value = {};
  otherIssues.value = [];
}

function resetInputs(next: FunctionContent | null): void {
  if (!argumentsTouched.value) {
    argumentsText.value = initialArguments(next?.input_schema);
  }
  config.value = configDraftOf(configItems(next?.config_schema), toolConfig.value?.config);
  clearIssues();
}

function start(): void {
  target.value = 'draft';
  version.value = null;
  argumentsTouched.value = false;
  result.value = null;
  resetInputs(props.draft);
}

watch(
  visible,
  (open) => {
    if (open) {
      start();
    }
  },
  { immediate: true },
);

watch(content, resetInputs);

watch(target, (value) => {
  const versionId = currentVersionId.value;
  if (value === 'current' && versionId && version.value?.id !== versionId) {
    void versionLoad.run(
      (signal) => getFunctionVersion(props.draft.tool_id, versionId, signal),
      (loaded) => {
        version.value = loaded;
      },
    );
  }
});

function editArguments(value: string): void {
  argumentsText.value = value;
  argumentsTouched.value = true;
  marks.value = [];
}

function editConfig(change: ConfigEdit): void {
  config.value = withConfigEdit(config.value, change);
  if (configIssues.value[change.name]) {
    configIssues.value = { ...configIssues.value, [change.name]: '' };
  }
}

function onRunError(error: unknown): void {
  const issues = schemaIssues(error);
  const { byName, rest } = configIssueErrors(issues);
  marks.value = argumentMarks(issues);
  configIssues.value = byName;
  otherIssues.value = rest
    .filter((issue) => !issue.path.startsWith('/arguments'))
    .map((issue) => issueText({ pointer: issue.path, message: issue.message }));
  showToolProblem(error);
}

function testBody(args: Record<string, unknown>): FunctionTestIn {
  const payload = configPayload(items.value, config.value);
  return {
    arguments: args,
    target: target.value,
    ...(Object.keys(payload.config).length > 0 ? { config: payload.config } : {}),
    ...(Object.keys(payload.secrets).length > 0 ? { secrets: payload.secrets } : {}),
  };
}

function run(): void {
  clearIssues();
  const parsed = parseJsonObject(argumentsText.value);
  if (!parsed.ok) {
    marks.value = [{ pointer: '', message: parsed.message }];
    return;
  }
  configIssues.value = configErrors(items.value, config.value);
  if (Object.keys(configIssues.value).length > 0 || versionLoad.loading) {
    return;
  }
  const body = testBody(parsed.value ?? {});
  result.value = null;
  void runLoad.run(
    (signal) => testFunction(props.draft.tool_id, body, signal),
    (out) => {
      result.value = out;
    },
  );
}
</script>

<template>
  <ElDrawer v-model="visible" :title="t('tools.function.test.title')" size="640px" append-to-body>
    <ElForm class="test-drawer" label-position="top" @submit.prevent="run">
      <ElFormItem>
        <ElRadioGroup v-model="target" name="target">
          <ElRadioButton value="draft">{{ t('tools.function.test.targets.draft') }}</ElRadioButton>
          <ElRadioButton value="current" :disabled="!currentVersionId">
            {{ t('tools.function.test.targets.current') }}
          </ElRadioButton>
        </ElRadioGroup>
      </ElFormItem>
      <div v-loading="versionLoad.loading">
        <ElFormItem
          :label="t('tools.function.test.arguments')"
          :error="argumentsError"
          :show-message="false"
        >
          <CodeEditor
            :model-value="argumentsText"
            language="json"
            :max-length="SCHEMA_MAX_LENGTH"
            :marks="marks"
            :aria-label="t('tools.function.test.arguments')"
            @update:model-value="editArguments"
          />
          <ul v-if="marks.length > 0" class="test-drawer__issues" role="alert">
            <li v-for="(mark, index) in marks" :key="index">{{ issueText(mark) }}</li>
          </ul>
        </ElFormItem>
        <template v-if="items.length > 0">
          <h4 class="test-drawer__section">{{ t('tools.function.test.config') }}</h4>
          <ConfigFields
            :draft="config"
            :items="items"
            :hints="toolConfig?.secret_hints"
            :errors="configIssues"
            @edit="editConfig"
          />
        </template>
      </div>
      <ul v-if="otherIssues.length > 0" class="test-drawer__issues" role="alert">
        <li v-for="(issue, index) in otherIssues" :key="index">{{ issue }}</li>
      </ul>
      <div class="test-drawer__run">
        <ElButton type="primary" native-type="submit" :loading="runLoad.loading">
          {{ t('tools.function.test.run') }}
        </ElButton>
        <span class="test-drawer__warning">{{ t('tools.function.test.realRun') }}</span>
      </div>
    </ElForm>
    <TestResult v-if="result" class="test-drawer__result" :result="result" />
  </ElDrawer>
</template>

<style scoped lang="scss">
.test-drawer {
  &__section {
    margin: 0 0 8px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__issues {
    width: 100%;
    padding-left: 18px;
    margin: 4px 0 12px;
    font-size: 12px;
    line-height: 1.6;
    color: var(--el-color-danger);
  }

  &__run {
    display: flex;
    gap: 12px;
    align-items: center;
  }

  &__warning {
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-warning-dark-2);
  }

  &__result {
    padding-top: 16px;
    margin-top: 16px;
    border-top: 1px solid var(--el-border-color-lighter);
  }
}
</style>
