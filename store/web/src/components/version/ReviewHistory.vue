<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import type { Review } from '@/api/types';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { formatTime } from '@/utils/format';

/** 审核记录：这个版本号每次上传的结论和意见，最近的在前（docs/design/store-v1.md 4.7） */
defineProps<{
  reviews: readonly Review[];
  /** 现在这次上传的 ID；别的是驳回以后又重新上传的 */
  versionId: string;
}>();

const { t } = useI18n();
</script>

<template>
  <ul v-if="reviews.length > 0" class="review-history">
    <li v-for="review in reviews" :key="review.id" class="review-history__item">
      <div class="review-history__head">
        <StatusTag
          :tone="review.decision === 'approve' ? 'success' : 'danger'"
          :label="t(`review.decision.${review.decision}`)"
        />
        <span>{{ review.reviewer.display_name ?? t('common.deletedAccount') }}</span>
        <span class="review-history__time">{{ formatTime(review.created_at) }}</span>
        <StatusTag v-if="review.version_id !== versionId" :label="t('review.earlierUpload')" />
      </div>
      <p v-if="review.comment" class="review-history__comment">{{ review.comment }}</p>
    </li>
  </ul>
  <EmptyState v-else :text="t('review.noHistory')" />
</template>

<style scoped lang="scss">
.review-history {
  padding: 0;
  margin: 0;
  list-style: none;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;

  &__item {
    padding: 12px 16px;

    + .review-history__item {
      border-top: 1px solid var(--ap-border-color);
    }
  }

  &__head {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 12px;
    align-items: center;
  }

  &__time {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__comment {
    margin: 8px 0 0;
    line-height: 1.6;
    overflow-wrap: anywhere;
    white-space: pre-wrap;
  }
}
</style>
