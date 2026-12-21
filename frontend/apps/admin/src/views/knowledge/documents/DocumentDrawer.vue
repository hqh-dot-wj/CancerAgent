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
import { type DocumentDetailOut, getDocument } from '@/api/knowledgeDocuments';
import { problemMessage } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import DocumentStatusTag from './DocumentStatusTag.vue';
import {
  figuresText,
  parseSummary,
  shaPrefix,
  type Translator,
  warningText,
} from './documentFormat';
import ParagraphList from './ParagraphList.vue';

/**
 * 文档详情：标题是文件名，旁边是状态；下面依次是基本信息（指纹前 12 位、上传人、版本）、
 * 解析报告（页数、图片统计、告警，没有可展示的项时不显示）和段落列表。每次打开都重新拉详情。
 */
const props = defineProps<{
  kbId: string;
  documentId: string;
}>();

const visible = defineModel<boolean>({ required: true });

/** 解析报告一行放三项：总页数、本地页数、OCR 页数；图片和告警各占一整行 */
const REPORT_COLUMNS = 3;

const { t } = useI18n();
const translator: Translator = { t: (key, named) => t(key, named) };
const detail = shallowRef<DocumentDetailOut>();
const load = useLatestLoad();
const report = computed(() => parseSummary(detail.value?.parse_report));

function reload(): Promise<void> {
  return load.run(
    (signal) => getDocument(props.kbId, props.documentId, signal),
    (next) => {
      detail.value = next;
    },
  );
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
    <!-- 抽屉的 aria-labelledby 指向 titleId：文件名就是抽屉的可访问名称 -->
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
        <section v-if="report" class="document-drawer__section">
          <h3 class="document-drawer__heading">{{ t('kbDocuments.detail.report') }}</h3>
          <ElDescriptions :column="REPORT_COLUMNS" border>
            <ElDescriptionsItem
              v-if="report.pagesTotal !== undefined"
              :label="t('kbDocuments.detail.pagesTotal')"
            >
              {{ report.pagesTotal }}
            </ElDescriptionsItem>
            <ElDescriptionsItem
              v-if="report.pagesLocal !== undefined"
              :label="t('kbDocuments.detail.pagesLocal')"
            >
              {{ report.pagesLocal }}
            </ElDescriptionsItem>
            <ElDescriptionsItem
              v-if="report.pagesOcr !== undefined"
              :label="t('kbDocuments.detail.pagesOcr')"
            >
              {{ report.pagesOcr }}
            </ElDescriptionsItem>
            <ElDescriptionsItem
              v-if="report.figures"
              :label="t('kbDocuments.detail.figures')"
              :span="REPORT_COLUMNS"
            >
              {{ figuresText(report.figures, translator) }}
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
          <ParagraphList :key="documentId" :kb-id="kbId" :document-id="documentId" />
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
