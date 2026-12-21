<script setup lang="ts">
import {
  ElButton,
  ElDescriptions,
  ElDescriptionsItem,
  ElDrawer,
  ElTag,
  vLoading,
} from 'element-plus';
import { computed, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { type DocumentDetailOut, type DocumentOut, getDocument } from '@/api/knowledgeDocuments';
import { problemMessage } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import DocumentMetaBar from './DocumentMetaBar.vue';
import DocumentStatusTag from './DocumentStatusTag.vue';
import { parseSummary, shaPrefix, type Translator, warningText } from './documentFormat';
import ParagraphList from './ParagraphList.vue';
import { REPORT_COLUMNS, reportItems } from './reportItems';

/**
 * 文档详情：标题是文件名，旁边是状态；下面依次是基本信息、来源/标签/过期时间治理、
 * 解析报告和段落列表（editable 为真且文档已就绪时可在线治理段落）。
 */
const props = withDefaults(
  defineProps<{
    kbId: string;
    documentId: string;
    editable?: boolean;
  }>(),
  { editable: false },
);

const visible = defineModel<boolean>({ required: true });

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const translator: Translator = { t: (key, named) => t(key, named) };
const detail = shallowRef<DocumentDetailOut>();
const load = useLatestLoad();
const report = computed(() => parseSummary(detail.value?.parse_report));
const items = computed(() => (report.value ? reportItems(report.value, translator) : []));
const canEditParagraphs = computed(() => props.editable && detail.value?.status === 'ready');

function reload(): Promise<void> {
  return load.run(
    (signal) => getDocument(props.kbId, props.documentId, signal),
    (next) => {
      detail.value = next;
    },
  );
}

function onMetaUpdated(updated: DocumentOut): void {
  if (detail.value) {
    detail.value = { ...detail.value, ...updated };
  }
  emit('changed');
}

watch(
  () => [visible.value, props.documentId] as const,
  ([open]) => {
    if (open) {
      detail.value = undefined;
      void reload();
    }
  },
  { immediate: true },
);
</script>

<template>
  <ElDrawer v-model="visible" size="720px" append-to-body destroy-on-close>
    <template #header="{ titleId }">
      <div class="document-drawer__title">
        <h2 :id="titleId" class="document-drawer__name">{{ detail?.name ?? '' }}</h2>
        <DocumentStatusTag v-if="detail" :document="detail" />
      </div>
    </template>
    <div v-loading="load.loading" class="document-drawer">
      <EmptyState v-if="load.failed" :text="problemMessage(load.error)">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
      <template v-else-if="detail">
        <ElDescriptions :column="REPORT_COLUMNS" border>
          <ElDescriptionsItem :label="t('kbDocuments.detail.sha256')">
            <code :title="detail.sha256">{{ shaPrefix(detail.sha256) }}</code>
          </ElDescriptionsItem>
          <ElDescriptionsItem :label="t('kbDocuments.detail.uploadedBy')">
            {{ detail.uploaded_by }}
          </ElDescriptionsItem>
          <ElDescriptionsItem :label="t('kbDocuments.detail.version')">
            {{ detail.active_version }}
          </ElDescriptionsItem>
        </ElDescriptions>
        <DocumentMetaBar
          :kb-id="kbId"
          :detail="detail"
          :editable="editable"
          @updated="onMetaUpdated"
        />
        <section v-if="report" class="document-drawer__section">
          <h3 class="document-drawer__heading">{{ t('kbDocuments.detail.report') }}</h3>
          <ElDescriptions :column="REPORT_COLUMNS" border>
            <ElDescriptionsItem
              v-for="item in items"
              :key="item.key"
              :label="item.label"
              :span="item.span"
            >
              {{ item.value }}
            </ElDescriptionsItem>
            <ElDescriptionsItem
              v-if="report.warnings.length > 0"
              :label="t('kbDocuments.detail.warnings')"
              :span="REPORT_COLUMNS"
            >
              <span class="document-drawer__warnings">
                <ElTag
                  v-for="warning in report.warnings"
                  :key="warning"
                  type="warning"
                  size="small"
                >
                  {{ warningText(warning, translator) }}
                </ElTag>
              </span>
            </ElDescriptionsItem>
          </ElDescriptions>
        </section>
        <section class="document-drawer__section">
          <h3 class="document-drawer__heading">{{ t('kbDocuments.detail.paragraphs') }}</h3>
          <ParagraphList
            :key="documentId"
            :kb-id="kbId"
            :document-id="documentId"
            :editable="canEditParagraphs"
            @changed="emit('changed')"
          />
        </section>
      </template>
    </div>
  </ElDrawer>
</template>

<style scoped lang="scss">
.document-drawer {
  min-height: 120px;

  &__title {
    display: flex;
    flex: 1;
    gap: 8px;
    align-items: center;
    min-width: 0;
  }

  &__name {
    margin: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 18px;
    font-weight: 600;
    line-height: 1.4;
    color: var(--ap-text-primary);
    white-space: nowrap;
  }

  code {
    font-family: var(--el-font-family-mono, monospace);
  }

  &__section {
    margin-top: 20px;
  }

  &__heading {
    margin: 0 0 8px;
    font-size: 14px;
    font-weight: 600;
    color: var(--ap-text-primary);
  }

  &__warnings {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 4px;
  }
}
</style>
