<script setup lang="ts">
import { ResourceLevel } from '@agent-platform/shared';
import { ElButton, ElDialog } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SubjectOut } from '@/api/directory';
import type { UserBrief } from '@/api/grants';
import { SubjectPicker } from '@/components/iam';

/**
 * 转移所有者：选一个启用中的用户（排除当前所有者），后果写在确认按钮上方。
 * 调用方负责只在有 transfer 动作和 iam.directory.read 时打开。submit 返回 true 时关闭。
 */
defineOptions({ name: 'TransferOwnerDialog' });

const visible = defineModel<boolean>({ required: true });

const props = defineProps<{
  owner: UserBrief;
  submit: (target: SubjectOut) => Promise<boolean>;
}>();

/** 转移后原所有者保留的级别（后端 grant_service.FORMER_OWNER_LEVEL） */
const FORMER_OWNER_LEVEL = ResourceLevel.Manage;

const { t } = useI18n();
const target = ref<SubjectOut[]>([]);
const submitting = ref(false);

const exclude = computed(() => [{ subject_type: 'user' as const, subject_id: props.owner.id }]);
const consequence = computed(() =>
  t('grant.transferConsequence', {
    owner: props.owner.display_name,
    level: t(`grant.levels.${FORMER_OWNER_LEVEL}`),
  }),
);

async function confirm(): Promise<void> {
  const next = target.value[0];
  if (!next || submitting.value) {
    return;
  }
  submitting.value = true;
  try {
    if (await props.submit(next)) {
      visible.value = false;
    }
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <ElDialog
    v-model="visible"
    :title="t('grant.transferTitle')"
    width="480px"
    append-to-body
    :close-on-click-modal="false"
    @closed="target = []"
  >
    <SubjectPicker
      v-model="target"
      :types="['user']"
      :exclude="exclude"
      :placeholder="t('grant.transferTarget')"
    />
    <p class="transfer-owner__consequence">{{ consequence }}</p>
    <template #footer>
      <ElButton @click="visible = false">{{ t('common.cancel') }}</ElButton>
      <ElButton
        type="primary"
        :disabled="target.length === 0"
        :loading="submitting"
        @click="confirm"
      >
        {{ t('grant.transfer') }}
      </ElButton>
    </template>
  </ElDialog>
</template>

<style scoped lang="scss">
.transfer-owner__consequence {
  margin: 12px 0 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--el-color-warning);
}
</style>
