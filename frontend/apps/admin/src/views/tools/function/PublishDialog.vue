<script setup lang="ts">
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
import {
  type FunctionDraftOut,
  type FunctionVersionOut,
  getFunctionVersion,
  publishFunction,
  schemaIssues,
} from '@/api/toolFunctions';
import HiddenSubmit from '@/components/common/HiddenSubmit.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import OperationDiff from '../detail/OperationDiff.vue';
import { toolProblemText } from '../problems';
import { NOTE_MAX_LENGTH } from './functionForm';
import { publishDiff, sideEffectDropped } from './publishDiff';

/**
 * 发布（executor-v1.md 10.2、11.3）：填发布说明，看草稿和当前版本的差异（还没发布过时和空的比），点「发布」。
 * - 草稿和当前版本相同时只写一句话，不能发布；
 * - 副作用从「有」改成「没有」时，按钮旁写明调用前不再询问用户；
 * - 被拒且带 issues（schema 不合规、签名对不上）时关掉弹窗、emit rejected，由页签标到字段上；
 *   其余错误写在弹窗底部。成功后 emit published。
 * 打开前页签已经保存了草稿，这里比的、发布的都是保存过的草稿。
 */
defineOptions({ name: 'FunctionPublishDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  draft: FunctionDraftOut;
  /** 工具的当前版本（ToolOut.function）；还没发布过时为 null */
  currentVersionId: string | null;
}>();

const emit = defineEmits<{
  published: [version: FunctionVersionOut];
  rejected: [error: unknown];
}>();

const { t } = useI18n();
const current = shallowRef<FunctionVersionOut | null>(null);
const loadError = ref('');
const load = useLatestLoad({
  onError: (error) => {
    loadError.value = toolProblemText(error);
  },
});
const note = ref('');
const submitting = ref(false);
const submitError = ref('');

const sections = computed(() => publishDiff(props.draft, current.value));
const unchanged = computed(() => current.value !== null && sections.value.length === 0);
const dropped = computed(() => sideEffectDropped(props.draft, current.value));
const ready = computed(() => !load.loading && !unchanged.value);

function start(): void {
  note.value = '';
  submitError.value = '';
  loadError.value = '';
  current.value = null;
  const versionId = props.currentVersionId;
  if (versionId) {
    void load.run(
      (signal) => getFunctionVersion(props.draft.tool_id, versionId, signal),
      (version) => {
        current.value = version;
      },
    );
  }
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

function publishedText(version: FunctionVersionOut): string {
  return version.id === props.currentVersionId
    ? t('tools.toast.publishedSame')
    : t('tools.toast.published', { version: version.number });
}

async function submit(): Promise<void> {
  if (!ready.value || submitting.value) {
    return;
  }
  const text = note.value.trim();
  submitting.value = true;
  submitError.value = '';
  try {
    const version = await publishFunction(props.draft, text ? { note: text } : {});
    ElMessage.success(publishedText(version));
    visible.value = false;
    emit('published', version);
  } catch (error) {
    if (schemaIssues(error).length > 0) {
      visible.value = false;
      emit('rejected', error);
    } else {
      submitError.value = toolProblemText(error);
    }
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    class="publish-dialog"
    :title="t('tools.function.actions.publish')"
    width="760px"
    append-to-body
    :close-on-click-modal="false"
  >
    <ElForm label-position="top" @submit.prevent="submit">
      <ElFormItem :label="t('tools.function.publish.note')">
        <ElInput v-model="note" name="note" autocomplete="off" :maxlength="NOTE_MAX_LENGTH" />
      </ElFormItem>
      <HiddenSubmit />
    </ElForm>
    <div v-loading="load.loading" class="publish-dialog__changes">
      <ElAlert v-if="loadError" type="error" :title="loadError" :closable="false" show-icon />
      <p v-else-if="unchanged" class="publish-dialog__unchanged">
        {{ t('tools.function.publish.unchanged') }}
      </p>
      <template v-else-if="!load.loading">
        <section v-for="section in sections" :key="section.field" class="publish-dialog__section">
          <h4 class="publish-dialog__label">{{ t(`tools.function.fields.${section.field}`) }}</h4>
          <OperationDiff class="publish-dialog__diff" :lines="section.lines" />
        </section>
      </template>
    </div>
    <template #footer>
      <div class="publish-dialog__footer">
        <span v-if="submitError" class="publish-dialog__error" role="alert">{{ submitError }}</span>
        <span v-else-if="dropped" class="publish-dialog__hint">
          {{ t('tools.operations.noSideEffectConfirm', { name: draft.operation }) }}
        </span>
        <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
        <ElButton type="primary" :loading="submitting" :disabled="!ready" @click="submit">
          {{ t('tools.function.actions.publish') }}
        </ElButton>
      </div>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.publish-dialog {
  &__changes {
    display: flex;
    flex-direction: column;
    gap: 12px;
    min-height: 64px;
    max-height: 480px;
    overflow: auto;
  }

  &__section {
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  &__label {
    margin: 0;
    font-size: 13px;
    font-weight: 500;
    color: var(--ap-text-secondary);
  }

  &__diff {
    max-height: 320px;
  }

  &__unchanged {
    margin: 0;
    font-size: 13px;
    color: var(--ap-text-secondary);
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

  &__error {
    flex: 1;
    font-size: 13px;
    line-height: 1.5;
    color: var(--el-color-danger);
    text-align: left;
  }
}
</style>
