<script setup lang="ts">
import { ElButton, ElCheckbox, ElCheckboxGroup, ElForm, ElInput, ElMessage } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { showProblem } from '@/api/problem';
import { approveVersion, claimReview, rejectVersion } from '@/api/reviews';
import type { ChecklistItem, VersionDetail } from '@/api/types';
import { useNow } from '@/composables/useNow';
import { useDraftStore } from '@/stores/drafts';
import { useSessionStore } from '@/stores/session';
import { formatTime } from '@/utils/format';
import { COMMENT_MAX_LENGTH } from '@/utils/limits';

/**
 * 审核页底部的结论栏（docs/design/store-v1.md 4.7）：先认领，清单六项全勾才能通过，
 * 驳回必须写意见。认领过期以后要重新认领。勾的、写的按版本记成草稿，重新认领、重新登录以后都还在。
 */
const CHECKLIST: readonly ChecklistItem[] = [
  'all_files_read',
  'no_hostile_instructions',
  'code_matches_description',
  'domains_declared',
  'no_hardcoded_secrets',
  'side_effects_declared',
];

const props = defineProps<{
  version: VersionDetail;
}>();

const emit = defineEmits<{
  /** 认领变了，或者提交失败、状态可能变了，要重新加载版本 */
  changed: [];
  decided: [];
}>();

const { t } = useI18n();
const session = useSessionStore();
const now = useNow();
const drafts = useDraftStore();

const draftKey = `review:${props.version.id}`;
const draft = drafts.open(draftKey, () => ({ checked: [] as ChecklistItem[], comment: '' }));
const running = ref<'claim' | 'approve' | 'reject'>();

/**
 * 正在审的人。别人的认领到时间就算没有；自己的不按这台电脑的钟判断，钟快了会把刚认领的当成过期。
 * 真过期了，提交时后端返回 REVIEW_NOT_CLAIMED，重新加载以后就没有认领了。
 */
const claim = computed(() => {
  const found = props.version.claim;
  if (!found) {
    return null;
  }
  const own = found.account.id === session.me?.id;
  return own || Date.parse(found.until) > now.value ? found : null;
});
const mine = computed(() => claim.value !== null && claim.value.account.id === session.me?.id);
const claimText = computed(() => {
  if (!claim.value) {
    return t('review.unclaimed');
  }
  const name = claim.value.account.display_name ?? t('common.deletedAccount');
  const time = formatTime(claim.value.until);
  return mine.value ? t('review.claimedUntil', { time }) : t('review.claimedBy', { name, time });
});
const canApprove = computed(() => mine.value && draft.checked.length === CHECKLIST.length);
const canReject = computed(() => mine.value && draft.comment.trim() !== '');

async function run(action: 'claim' | 'approve' | 'reject', task: () => Promise<unknown>) {
  running.value = action;
  try {
    await task();
  } catch (error) {
    showProblem(error);
    emit('changed');
  } finally {
    running.value = undefined;
  }
}

function take(): Promise<void> {
  return run('claim', async () => {
    await claimReview(props.version.id);
    emit('changed');
  });
}

function onDecided(message: string): void {
  drafts.drop(draftKey);
  ElMessage.success(message);
  emit('decided');
}

function approve(): Promise<void> {
  return run('approve', async () => {
    const note = draft.comment.trim();
    await approveVersion(props.version.id, {
      checklist: draft.checked,
      comment: note || undefined,
    });
    onDecided(t('review.approved'));
  });
}

function reject(): Promise<void> {
  return run('reject', async () => {
    await rejectVersion(props.version.id, draft.comment.trim());
    onDecided(t('review.rejected'));
  });
}
</script>

<template>
  <section class="review-panel" :aria-label="t('review.action')">
    <ElForm :disabled="!mine" @submit.prevent>
      <ElCheckboxGroup v-model="draft.checked" class="review-panel__checklist">
        <ElCheckbox v-for="item in CHECKLIST" :key="item" :value="item">
          {{ t(`review.checklist.${item}`) }}
        </ElCheckbox>
      </ElCheckboxGroup>
      <ElInput
        v-model="draft.comment"
        type="textarea"
        name="comment"
        :autosize="{ minRows: 1, maxRows: 5 }"
        resize="none"
        :maxlength="COMMENT_MAX_LENGTH"
        :placeholder="t('review.comment')"
        :aria-label="t('review.comment')"
      />
    </ElForm>
    <div class="review-panel__foot">
      <span class="review-panel__claim">{{ claimText }}</span>
      <ElButton
        v-if="mine || !claim"
        type="primary"
        :link="mine"
        :loading="running === 'claim'"
        @click="take"
      >
        {{ t(mine ? 'review.renew' : 'review.claim') }}
      </ElButton>
      <div v-if="mine" class="review-panel__decide">
        <ElButton
          type="danger"
          plain
          :disabled="!canReject || running !== undefined"
          :loading="running === 'reject'"
          @click="reject"
        >
          {{ t('review.reject') }}
        </ElButton>
        <ElButton
          type="primary"
          :disabled="!canApprove || running !== undefined"
          :loading="running === 'approve'"
          @click="approve"
        >
          {{ t('review.approve') }}
        </ElButton>
      </div>
    </div>
  </section>
</template>

<style scoped lang="scss">
.review-panel {
  position: sticky;
  bottom: 0;
  z-index: 10;
  padding: 12px 16px;
  margin-top: 16px;
  background: var(--ap-bg-surface);
  border: 1px solid var(--ap-border-color);
  border-radius: 6px;
  box-shadow: 0 -4px 12px rgb(15 23 42 / 8%);

  &__checklist {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 0 16px;
    margin-bottom: 8px;
    line-height: 1.5;

    :deep(.el-checkbox) {
      margin-right: 0;
    }
  }

  &__foot {
    display: flex;
    gap: 12px;
    align-items: center;
    min-height: 32px;
    margin-top: 10px;
  }

  &__claim {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__decide {
    margin-left: auto;
  }
}
</style>
