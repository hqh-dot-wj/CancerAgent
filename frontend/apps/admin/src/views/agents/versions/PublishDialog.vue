<script setup lang="ts">
import { problemCode, problemIssues } from '@agent-platform/api-client';
import {
  ElAlert,
  ElButton,
  ElDialog,
  ElForm,
  ElFormItem,
  ElInput,
  ElMessage,
  vLoading,
} from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type AgentOut, type AgentVersionOut, getDraftIssues, publishAgent } from '@/api/agents';
import { problemMessage } from '@/api/problem';
import { nameIssueText } from '@/components/iam/names';
import { useLatestLoad } from '@/composables/useLatestLoad';
import type { Issue } from '@/workflow/dsl/types';
import { useDraftEditorContext } from '@/workflow/editor/context';
import IssueList from '@/workflow/editor/IssueList.vue';
import { agentAllows } from '../tabs';

/**
 * 发布弹窗（admin-agent-v1.md 第 6 节「发布」）：打开时先 flush，再列出问题，有 error 级时不能发布；
 * 带草稿的 If-Match 发布。页头的「发布」打开它，成功后 emit published，详情页重新拉智能体。
 * 草稿从注入的编辑器取。对外的 props、emits 是契约，不改。
 *
 * - 列出的问题：有 edit 时按发布的标准再查一遍（draft/issues?scope=publish，含使用权，保存时查不出）；
 *   查不了、或查的不是这一版草稿时用最近一次保存的；发布被拒（400 GRAPH_INVALID）时换成被拒的问题；
 * - flush 失败时服务端的草稿不是页面上这一版，不让发布；
 * - 412：打开时已经 flush 过，还对不上就是别人改过，关掉弹窗交给冲突对话框，处理完再发布。
 */
defineOptions({ name: 'PublishDialog' });

const props = defineProps<{ modelValue: boolean; agent: AgentOut }>();

const emit = defineEmits<{
  'update:modelValue': [open: boolean];
  published: [version: AgentVersionOut];
}>();

/** 同后端 PUBLISH_NOTE_MAX_LENGTH */
const NOTE_MAX_LENGTH = 200;
const ETAG_MISMATCH = 'ETAG_MISMATCH';
const GRAPH_INVALID = 'GRAPH_INVALID';

interface Prepared {
  /** flush 成功：服务端的草稿就是页面上这一版 */
  saved: boolean;
  /** 按发布的标准查出的问题；没查时为 null */
  issues: readonly Issue[] | null;
}

const { t } = useI18n();
const editor = useDraftEditorContext();
const preparing = useLatestLoad();
const note = ref('');
const noteError = ref('');
const formError = ref('');
const saved = ref(true);
const submitting = ref(false);
/** 服务端按发布的标准查出的问题（打开时的检查、发布被拒）；为 null 时用最近一次保存的 */
const checked = shallowRef<readonly Issue[] | null>(null);

const visible = computed({
  get: () => props.modelValue,
  set: (open: boolean) => emit('update:modelValue', open),
});
/** 草稿没存上（flush 为 false，或出了意外）：服务端的草稿不是页面上这一版 */
const unsaved = computed(() => !saved.value || preparing.failed);
const issues = computed(() => checked.value ?? editor.issues.value);
const blocked = computed(() => issues.value.some((issue) => issue.level === 'error'));
const publishable = computed(
  () => !preparing.loading && !unsaved.value && !blocked.value && editor.meta.value !== null,
);

async function precheck(signal: AbortSignal): Promise<readonly Issue[] | null> {
  if (!agentAllows(props.agent, 'edit')) {
    return null;
  }
  try {
    const result = await getDraftIssues(props.agent.id, 'publish', signal);
    return result.revision === editor.meta.value?.revision ? result.issues : null;
  } catch {
    // 检查失败不挡发布：用最近一次保存的问题，真有问题时发布会被拒
    return null;
  }
}

async function prepare(signal: AbortSignal): Promise<Prepared> {
  if (!(await editor.flush())) {
    return { saved: false, issues: null };
  }
  return { saved: true, issues: await precheck(signal) };
}

function start(): void {
  saved.value = true;
  checked.value = null;
  void preparing.run(prepare, (result) => {
    saved.value = result.saved;
    checked.value = result.issues;
  });
}

watch(
  () => props.modelValue,
  (open) => {
    if (!open) {
      return;
    }
    note.value = '';
    noteError.value = '';
    formError.value = '';
    start();
  },
  { immediate: true },
);

function onFailed(error: unknown): void {
  const code = problemCode(error);
  if (code === ETAG_MISMATCH) {
    visible.value = false;
    editor.reportConflict();
    return;
  }
  const rejected = code === GRAPH_INVALID ? problemIssues(error) : [];
  if (rejected.length === 0) {
    formError.value = problemMessage(error);
    return;
  }
  checked.value = rejected;
  editor.showIssues(rejected);
}

async function submit(): Promise<void> {
  if (!publishable.value || submitting.value) {
    return;
  }
  noteError.value = nameIssueText(note.value, { multiline: true });
  if (noteError.value) {
    return;
  }
  submitting.value = true;
  formError.value = '';
  try {
    const body = { note: note.value.trim() };
    const version = await publishAgent(props.agent.id, body, editor.meta.value?.etag);
    visible.value = false;
    ElMessage.success(t('agentVersions.toast.published', { version: version.version }));
    emit('published', version);
  } catch (error) {
    onFailed(error);
  } finally {
    submitting.value = false;
  }
}

/** 点一行：编辑器换上这些问题（权限类的问题保存时查不出，字段下才显示得出来）并定位，弹窗关掉 */
function locate(issue: Issue): void {
  if (checked.value) {
    editor.showIssues(checked.value);
  }
  visible.value = false;
  editor.requestFocus(issue);
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('agentVersions.publish.title')"
    width="560px"
    append-to-body
    :close-on-click-modal="false"
  >
    <div v-loading="preparing.loading" class="publish-dialog">
      <ElAlert
        v-if="unsaved"
        class="publish-dialog__block"
        type="error"
        :title="t('agentVersions.publish.unsaved')"
        :closable="false"
        show-icon
      >
        <ElButton link type="primary" @click="start">{{ t('common.retry') }}</ElButton>
      </ElAlert>
      <div v-else-if="issues.length > 0" class="publish-dialog__block publish-dialog__issues">
        <IssueList :issues="issues" :graph="editor.graph.value" @locate="locate" />
      </div>
      <ElForm label-position="top" @submit.prevent>
        <ElFormItem :label="t('agentVersions.publish.note')" :error="noteError">
          <ElInput
            v-model="note"
            type="textarea"
            name="note"
            :rows="3"
            :maxlength="NOTE_MAX_LENGTH"
            show-word-limit
            @input="noteError = ''"
          />
        </ElFormItem>
      </ElForm>
      <ElAlert
        v-if="formError"
        class="publish-dialog__block"
        type="error"
        :title="formError"
        :closable="false"
        show-icon
      />
      <p class="publish-dialog__hint">{{ t('agentVersions.publish.hint') }}</p>
    </div>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton type="primary" :loading="submitting" :disabled="!publishable" @click="submit">
        {{ t('agentVersions.publish.submit') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.publish-dialog {
  &__block {
    margin-bottom: 16px;
  }

  // 问题多时在弹窗里滚动，说明和按钮留在原位
  &__issues {
    max-height: 280px;
    overflow: auto;
  }

  &__hint {
    margin: 0;
    font-size: 13px;
    line-height: 1.6;
    color: var(--el-color-warning);
  }
}
</style>
