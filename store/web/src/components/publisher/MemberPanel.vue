<script setup lang="ts">
import { ElButton, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, ref, shallowRef, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage, showProblem } from '@/api/problem';
import { deleteInvitation, listMembers, removeMember } from '@/api/publishers';
import type { InvitationCreated, MemberRole, Members } from '@/api/types';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import OnceLinkDialog from '@/components/common/OnceLinkDialog.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { useSessionStore } from '@/stores/session';
import { EMPTY_VALUE, formatTime } from '@/utils/format';
import InviteDialog from './InviteDialog.vue';

/**
 * 一个发布者的成员和还没接受的邀请，合在一张表里（docs/design/store-v1.md 4.2）。
 * 负责人能移除成员，发布者停用以后只能看；仓库管理员只能邀请负责人、作废邀请，不受停用影响。
 */
const props = defineProps<{
  publisher: string;
  asAdmin: boolean;
  /** 发布者停用了 */
  disabled: boolean;
}>();

/** 邀请的弹窗，按钮在页头 */
const inviting = defineModel<boolean>('inviting', { required: true });

interface MemberRow {
  /** 成员是账号 ID，邀请是邀请 ID */
  id: string;
  /** 邀请没有姓名 */
  name: string | null;
  email: string;
  role: MemberRole;
  joinedAt: string | null;
  /** 邀请的到期时间；成员为空 */
  expiresAt: string | null;
}

const { t } = useI18n();
const session = useSessionStore();
const found = shallowRef<Members>();
const load = useLatestLoad();
const created = shallowRef<InvitationCreated>();
const linkOpen = ref(false);
const canOperate = computed(() => props.asAdmin || !props.disabled);

const rows = computed<MemberRow[]>(() => [
  ...(found.value?.members ?? []).map((member) => ({
    id: member.account_id,
    name: member.display_name,
    email: member.email,
    role: member.role,
    joinedAt: member.created_at,
    expiresAt: null,
  })),
  ...(found.value?.invitations ?? []).map((invitation) => ({
    id: invitation.id,
    name: null,
    email: invitation.email,
    role: invitation.role,
    joinedAt: null,
    expiresAt: invitation.expires_at,
  })),
]);

function reload(): Promise<void> {
  return load.run(
    () => listMembers(props.publisher),
    (next) => (found.value = next),
  );
}

function canRemove(row: MemberRow): boolean {
  return !props.asAdmin && row.joinedAt !== null && row.id !== session.me?.id;
}

function onInvited(invitation: InvitationCreated): void {
  created.value = invitation;
  linkOpen.value = true;
  void reload();
}

// 重新加载失败时旧的内容还留着，原因弹出来说；空表的写在表里
watch(
  () => load.error,
  (error) => error && rows.value.length > 0 && showProblem(error),
);
void reload();
</script>

<template>
  <div>
    <ElTable v-loading="load.loading" :data="rows" row-key="id">
      <!-- @vue-generic {MemberRow} -->
      <ElTableColumn :label="t('members.columns.name')" min-width="140" show-overflow-tooltip>
        <template #default="{ row }">{{ row.name ?? EMPTY_VALUE }}</template>
      </ElTableColumn>
      <!-- @vue-generic {MemberRow} -->
      <ElTableColumn prop="email" :label="t('auth.email')" min-width="200" show-overflow-tooltip />
      <!-- @vue-generic {MemberRow} -->
      <ElTableColumn :label="t('members.columns.role')" width="100">
        <template #default="{ row }">
          <template v-if="row.role">{{ t(`members.role.${row.role}`) }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {MemberRow} -->
      <ElTableColumn :label="t('members.columns.joinedAt')" min-width="230">
        <template #default="{ row }">
          <span v-if="row.expiresAt" class="member-panel__pending">
            <StatusTag tone="warning" :label="t('members.invited')" />
            {{ t('members.expiresAt', { time: formatTime(row.expiresAt) }) }}
          </span>
          <template v-else>{{ formatTime(row.joinedAt) }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {MemberRow} -->
      <ElTableColumn v-if="canOperate" :label="t('common.actions')" width="140">
        <template #default="{ row }">
          <ConfirmAction
            v-if="row.expiresAt"
            :label="t('members.cancelInvitation')"
            :title="t('members.cancelTitle', { email: row.email })"
            :message="t('members.cancelWarning')"
            type="danger"
            link
            @confirm="deleteInvitation(publisher, row.id).finally(reload)"
          />
          <ConfirmAction
            v-else-if="row.id && canRemove(row)"
            :label="t('members.remove')"
            :title="t('members.removeTitle', { name: row.name })"
            :message="t('members.removeWarning')"
            type="danger"
            link
            @confirm="removeMember(publisher, row.id).finally(reload)"
          />
        </template>
      </ElTableColumn>
      <template #empty>
        <EmptyState :text="load.error ? problemMessage(load.error) : t('members.empty')">
          <template v-if="load.error" #default>
            <ElButton link type="primary" @click="reload">{{ t('common.retry') }}</ElButton>
          </template>
        </EmptyState>
      </template>
    </ElTable>
    <InviteDialog
      v-model="inviting"
      :publisher="publisher"
      :as-admin="asAdmin"
      @created="onInvited"
    />
    <OnceLinkDialog v-model="linkOpen" :invitation="created" />
  </div>
</template>

<style scoped lang="scss">
.member-panel__pending {
  display: inline-flex;
  gap: 8px;
  align-items: center;
}
</style>
