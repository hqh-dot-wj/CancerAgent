<script setup lang="ts">
import { vLoading } from 'element-plus';
import { watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';
import { showProblem } from '@/api/problem';
import LoadFailure from '@/components/common/LoadFailure.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import ReviewPanel from '@/components/review/ReviewPanel.vue';
import VersionContent from '@/components/version/VersionContent.vue';
import VersionFacts from '@/components/version/VersionFacts.vue';
import { useVersion } from '@/composables/useVersion';
import { ROUTE_NAMES } from '@/router/routes';

/** 审核页：版本的全部内容，底部是审核清单和结论。不在待审核的（刚被处理掉）只剩内容 */
defineOptions({ name: 'ReviewView' });

const { t } = useI18n();
const router = useRouter();
const page = useVersion();

function backToQueue(): void {
  void router.push({ name: ROUTE_NAMES.reviews });
}

// 重新加载失败时旧的内容还留着，原因弹出来说
watch(
  () => page.load.error,
  (error) => error && page.detail && showProblem(error),
);
</script>

<template>
  <div v-loading="page.load.loading && !page.detail" class="review">
    <template v-if="page.detail">
      <PageHeader
        :title="page.title"
        :crumbs="[{ label: t('menus.reviews'), to: { name: ROUTE_NAMES.reviews } }]"
      />
      <VersionFacts :version="page.detail" />
      <VersionContent :version="page.detail" :reference="page.reference" />
      <ReviewPanel
        v-if="page.detail.status === 'in_review'"
        :key="page.detail.id"
        :version="page.detail"
        @changed="page.reload()"
        @decided="backToQueue"
      />
    </template>
    <LoadFailure
      v-else-if="page.load.error"
      :error="page.load.error"
      :missing-text="t('errors.VERSION_NOT_FOUND')"
      @retry="page.reload()"
    />
  </div>
</template>

<style scoped lang="scss">
.review {
  min-height: 240px;
}
</style>
