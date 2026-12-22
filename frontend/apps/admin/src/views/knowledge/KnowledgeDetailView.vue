<script setup lang="ts">
import { ProblemDetailError } from '@agent-platform/api-client';
import { ElButton, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { getKnowledgeBase, type KnowledgeBaseOut } from '@/api/knowledge';
import type { DocumentStatus } from '@/api/knowledgeDocuments';
import { showProblem } from '@/api/problem';
import EmptyState from '@/components/common/EmptyState.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import { provideModelCatalog } from '@/components/model/useModelCatalog';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { ROUTE_NAMES } from '@/router/routes';
import KbHeader from './bases/KbHeader.vue';
import KbTabs from './bases/KbTabs.vue';
import { provideDocumentsJump } from './tabs';

const HTTP_NOT_FOUND = 404;

/**
 * 知识库详情（/knowledge/:kbId?tab=…）：页头与读数、页签。没有权限或不存在时接口 404，整页显示
 * 「知识库不存在或无权访问」。页签改了知识库（emit changed）时重新拉；删除成功后回列表。
 * 页头的「失败 n」「处理中 n」经 provideDocumentsJump 切到文档页签并带上状态筛选。
 */
defineOptions({ name: 'KnowledgeDetailView' });

const { t } = useI18n();
const route = useRoute();
const router = useRouter();
provideModelCatalog();

const kb = shallowRef<KnowledgeBaseOut>();
const notFound = ref(false);
const load = useLatestLoad({ onError: onLoadError });
const kbId = computed(() => String(route.params.kbId ?? ''));
const pendingStatus = ref<DocumentStatus | null>(null);
provideDocumentsJump({ pendingStatus });

function isNotFound(error: unknown): boolean {
  return error instanceof ProblemDetailError && error.problem.status === HTTP_NOT_FOUND;
}

/** 404（删掉了、权限被收回）整页换成「不存在」；已显示着的库再拉失败时只提示 */
function onLoadError(error: unknown): void {
  if (isNotFound(error)) {
    kb.value = undefined;
    notFound.value = true;
  } else if (kb.value) {
    showProblem(error);
  }
}

function reload(): Promise<void> {
  const id = kbId.value;
  return load.run(
    (signal) => getKnowledgeBase(id, signal),
    (next) => {
      kb.value = next;
      notFound.value = false;
    },
  );
}

function showDocuments(status: DocumentStatus): void {
  pendingStatus.value = status;
  void router.replace({ query: { ...route.query, tab: 'documents' } });
}

function backToList(): void {
  void router.push({ name: ROUTE_NAMES.knowledgeList });
}

// 离开详情页时 kbId 会变成空串，那时不再拉
watch(
  kbId,
  () => {
    if (route.name !== ROUTE_NAMES.knowledgeDetail) {
      return;
    }
    kb.value = undefined;
    notFound.value = false;
    void reload();
  },
  { immediate: true },
);
</script>

<template>
  <div v-loading="!kb && load.loading" class="knowledge-detail">
    <template v-if="kb">
      <KbHeader :kb="kb" @deleted="backToList" @show-documents="showDocuments" />
      <KbTabs :key="kb.id" :kb="kb" @changed="reload" />
    </template>
    <template v-else-if="notFound || load.failed">
      <PageHeader :title="t('menus.knowledge')" />
      <EmptyState v-if="notFound" :text="t('knowledge.notFound')" />
      <EmptyState v-else :text="t('common.loadFailed')">
        <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
      </EmptyState>
    </template>
  </div>
</template>

<style scoped lang="scss">
.knowledge-detail {
  min-height: 240px;
}
</style>
