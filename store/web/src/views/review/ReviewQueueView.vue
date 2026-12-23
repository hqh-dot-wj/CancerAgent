<script setup lang="ts">
import { ElButton, ElMessage, ElTableColumn } from 'element-plus';
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { onBeforeRouteLeave, RouterLink, useRouter } from 'vue-router';
import { showProblem } from '@/api/problem';
import { claimReview, listReviews } from '@/api/reviews';
import type { ReviewQueueItem } from '@/api/types';
import CursorTable from '@/components/common/CursorTable.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import RiskTag from '@/components/package/RiskTag.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useNow } from '@/composables/useNow';
import { reviewLocation, versionLocation } from '@/router/routes';
import { useSessionStore } from '@/stores/session';
import { EMPTY_VALUE, formatTime } from '@/utils/format';

/** 审核队列：先上传的在前。点「审核」先认领再进审核页；别人认领着的只能看（store-v1.md 4.7） */
defineOptions({ name: 'ReviewQueueView' });

const { t } = useI18n();
const router = useRouter();
const session = useSessionStore();
const list = useCursorList<ReviewQueueItem>(listReviews);
const now = useNow();
/** 正在认领哪个版本 */
const claiming = ref('');
/** 已经要去别的页面了：结果回来以后只弹提示，不再跳转 */
let left = false;

/** 到期的认领当作没有：后端也让别人认领了 */
function claimOf({ claim }: ReviewQueueItem): ReviewQueueItem['claim'] {
  return claim && Date.parse(claim.until) > now.value ? claim : null;
}

function canReview(item: ReviewQueueItem): boolean {
  const claim = claimOf(item);
  return !claim || claim.account.id === session.me?.id;
}

async function onClaimed({ package: pkg, version }: ReviewQueueItem): Promise<void> {
  if (left) {
    ElMessage.success(t('reviews.claimed', { name: pkg.display_name, version }));
  } else {
    await router.push(reviewLocation(pkg.id, version));
  }
}

async function onRefused(error: unknown): Promise<void> {
  showProblem(error);
  if (!left) {
    // 多半是刚被别人认领或者处理掉了，列表要跟上
    await list.reload();
  }
}

async function start(item: ReviewQueueItem): Promise<void> {
  claiming.value = item.version_id;
  try {
    await claimReview(item.version_id).then(() => onClaimed(item), onRefused);
  } finally {
    claiming.value = '';
  }
}

onBeforeRouteLeave(() => {
  left = true;
});
</script>

<template>
  <div>
    <PageHeader :title="t('menus.reviews')" />
    <CursorTable :list="list" :empty-text="t('reviews.empty')" row-key="version_id">
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('packages.columns.name')" min-width="220">
        <template #default="{ row }">
          <template v-if="row.package">
            <RouterLink class="text-link" :to="versionLocation(row.package.id, row.version)">
              {{ row.package.display_name }}
            </RouterLink>
            <div class="review-queue__id mono">{{ row.package.id }}</div>
          </template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('packages.columns.version')" width="100" show-overflow-tooltip>
        <template #default="{ row }">
          <span class="mono">{{ row.version }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('packages.columns.publisher')" min-width="100" show-overflow-tooltip>
        <template #default="{ row }">{{ row.package?.publisher.display_name }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('packages.columns.risk')" width="84">
        <template #default="{ row }"><RiskTag :risk="row.risk ?? null" /></template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('reviews.columns.reasons')" min-width="140">
        <template #default="{ row }">
          {{
            (row.reasons ?? [])
              .map((reason) => t(`reviews.reason.${reason}`))
              .join(t('common.listSeparator'))
          }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('packages.columns.uploadedAt')" width="142">
        <template #default="{ row }">{{ formatTime(row.uploaded_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('reviews.columns.claim')" width="132">
        <template #default="{ row }">
          <template v-if="claimOf(row)">
            <div>{{ row.claim?.account.display_name ?? t('common.deletedAccount') }}</div>
            <div class="review-queue__id">{{ formatTime(row.claim?.until) }}</div>
          </template>
          <span v-else>{{ EMPTY_VALUE }}</span>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {ReviewQueueItem} -->
      <ElTableColumn :label="t('common.actions')" width="90">
        <template #default="{ row }">
          <ElButton
            v-if="row.version_id && canReview(row)"
            link
            type="primary"
            :loading="claiming === row.version_id"
            :disabled="claiming !== ''"
            @click="start(row)"
          >
            {{ t(claimOf(row) ? 'review.resume' : 'review.action') }}
          </ElButton>
        </template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>

<style scoped lang="scss">
.review-queue__id {
  font-size: 12px;
  color: var(--ap-text-secondary);
}
</style>
