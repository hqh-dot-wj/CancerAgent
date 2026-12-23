<script setup lang="ts">
import { ElButton, ElForm, ElFormItem, vLoading } from 'element-plus';
import { computed, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolOut } from '@/api/tools';
import CodeField from '@/components/code/CodeField.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import DraftFields from './DraftFields.vue';
import { issueText, SOURCE_MAX_LENGTH } from './functionForm';
import PublishDialog from './PublishDialog.vue';
import TestDrawer from './TestDrawer.vue';
import { useFunctionDraft } from './useFunctionDraft';

/**
 * 函数工具的「代码」页签（executor-v1.md 10.2、11.3；只有 tool.manage 看得到）：工具栏是保存、从代码生成、
 * 试运行、发布；左边是代码，右边是其余字段。草稿怎么改都不影响线上。
 * 试运行、发布前有改动时先保存草稿，保存不成（问题标在字段上）就不打开。发布成功后重新拉草稿（操作名从此只读），
 * emit changed 让详情页重新拉工具。已吊销的工具只读，没有工具栏。
 */
defineOptions({ name: 'FunctionCodeTab' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const state = useFunctionDraft(() => props.tool.id);
const { draft, form, issues, warnings, dirty, busy, load } = state;
const editable = computed(() => props.tool.status !== 'revoked');
const working = computed(() => busy.value !== '');
const sourceIssues = computed(() => issues.value.filter((issue) => issue.field === 'source'));
const looseIssues = computed(() => issues.value.filter((issue) => issue.field === null));
const sourceError = computed(() => sourceIssues.value.map((issue) => issue.message).join('；'));
const currentVersionId = computed(() => props.tool.function?.current_version_id ?? null);
const publishing = ref(false);
const testing = ref(false);

watch(
  () => props.tool.id,
  () => void state.reload(),
  { immediate: true },
);

async function openTest(): Promise<void> {
  if (await state.ensureSaved()) {
    testing.value = true;
  }
}

async function openPublish(): Promise<void> {
  if (await state.ensureSaved()) {
    publishing.value = true;
  }
}

function onPublished(): void {
  void state.reload();
  emit('changed');
}
</script>

<template>
  <div v-loading="!draft && load.loading" class="code-tab">
    <template v-if="draft">
      <div v-if="editable" class="code-tab__toolbar">
        <ElButton
          type="primary"
          :loading="busy === 'save'"
          :disabled="!dirty || working"
          @click="state.save()"
        >
          {{ t('tools.function.actions.save') }}
        </ElButton>
        <ElButton :loading="busy === 'analyze'" :disabled="working" @click="state.analyze()">
          {{ t('tools.function.actions.analyze') }}
        </ElButton>
        <ElButton :disabled="working" @click="openTest">
          {{ t('tools.function.actions.test') }}
        </ElButton>
        <ElButton :disabled="working" @click="openPublish">
          {{ t('tools.function.actions.publish') }}
        </ElButton>
      </div>
      <ElForm
        class="code-tab__body"
        label-position="top"
        :disabled="!editable"
        @submit.prevent="state.save()"
      >
        <div class="code-tab__source">
          <ElFormItem
            :label="t('tools.function.fields.source')"
            :error="sourceError"
            :show-message="false"
          >
            <CodeField
              :model-value="form.source"
              :label="t('tools.function.fields.source')"
              language="python"
              :max-length="SOURCE_MAX_LENGTH"
              @update:model-value="state.update({ source: $event })"
            />
            <ul v-if="sourceIssues.length > 0" class="code-tab__issues" role="alert">
              <li v-for="(issue, index) in sourceIssues" :key="index">{{ issue.message }}</li>
            </ul>
          </ElFormItem>
          <ul v-if="looseIssues.length > 0" class="code-tab__issues" role="alert">
            <li v-for="(issue, index) in looseIssues" :key="index">{{ issueText(issue) }}</li>
          </ul>
        </div>
        <DraftFields
          :form="form"
          :issues="issues"
          :warnings="warnings"
          :operation-locked="draft.operation_locked"
          :readonly="!editable"
          @update="state.update"
        />
      </ElForm>
      <PublishDialog
        v-model="publishing"
        :draft="draft"
        :current-version-id="currentVersionId"
        @published="onPublished"
        @rejected="state.reject"
      />
      <TestDrawer v-model="testing" :tool="tool" :draft="draft" />
    </template>
    <EmptyState v-else-if="load.failed" :text="t('common.loadFailed')">
      <ElButton link type="primary" @click="state.reload()">{{ t('common.retry') }}</ElButton>
    </EmptyState>
  </div>
</template>

<style scoped lang="scss">
.code-tab {
  min-height: 240px;

  &__toolbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    margin-bottom: 16px;
  }

  &__body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(320px, 420px);
    gap: 0 24px;
    align-items: start;
  }

  &__source {
    min-width: 0;

    // 代码是这一页的主体，编辑器比表单里的默认高度高
    :deep(.code-editor .cm-editor) {
      min-height: 480px;
      max-height: calc(100vh - 280px);
    }
  }

  &__issues {
    width: 100%;
    padding-left: 18px;
    margin: 4px 0 0;
    font-size: 12px;
    line-height: 1.6;
    color: var(--el-color-danger);
  }
}

@media (width <= 1100px) {
  .code-tab__body {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
