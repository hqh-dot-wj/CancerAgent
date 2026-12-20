<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElMessage, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, onMounted, ref, shallowRef } from 'vue';
import { useI18n } from 'vue-i18n';
import { problemMessage, showProblem } from '@/api/problem';
import {
  listUserSessions,
  revokeUserSession,
  revokeUserSessions,
  type SessionOut,
  type UserOut,
} from '@/api/users';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import EmptyState from '@/components/common/EmptyState.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useLatestLoad } from '@/composables/useLatestLoad';
import { deviceLabel } from './device';
import { canRevokeSession, revocableCount } from './userRules';

/**
 * 会话页签（要 iam.session.read）：登录时间、最近活动、IP、设备，当前会话打标签。
 * 单条下线、全部下线要 iam.session.revoke；当前会话不给单独下线，全部下线对自己也保留它。
 */
const props = defineProps<{
  user: UserOut;
  isSelf: boolean;
}>();

const { t } = useI18n();
const sessions = shallowRef<SessionOut[]>([]);
// 下线后会重新拉列表：与还没回来的上一次请求并发时只认最后一次
const sessionsLoad = useLatestLoad();
const revoking = ref('');

const revocable = computed(() => revocableCount(sessions.value));
const revokeAllMessage = computed(() =>
  props.isSelf
    ? t('users.confirm.revokeAllSelf')
    : t('users.confirm.revokeAll', { name: props.user.display_name }),
);

function load(): Promise<void> {
  return sessionsLoad.run(
    (signal) => listUserSessions(props.user.id, signal),
    (result) => {
      sessions.value = result;
    },
  );
}

/** 会话可能已经过期（SESSION_NOT_FOUND）：提示后照样刷新列表 */
async function revoke(session: SessionOut): Promise<void> {
  revoking.value = session.session_id;
  try {
    await revokeUserSession(props.user.id, session.session_id);
    ElMessage.success(t('users.toast.revoked'));
  } catch (error) {
    showProblem(error);
  } finally {
    revoking.value = '';
  }
  await load();
}

async function revokeAll(): Promise<void> {
  await revokeUserSessions(props.user.id);
  ElMessage.success(t('users.toast.revoked'));
  await load();
}

onMounted(load);
</script>

<template>
  <div class="user-sessions">
    <Can perm="iam.session.revoke">
      <div class="user-sessions__toolbar">
        <ConfirmAction
          :label="t('users.sessions.revokeAll')"
          :message="revokeAllMessage"
          :disabled="revocable === 0"
          @confirm="revokeAll"
        />
      </div>
    </Can>
    <ElTable v-loading="sessionsLoad.loading" :data="sessions" row-key="session_id">
      <!-- @vue-generic {SessionOut} -->
      <ElTableColumn :label="t('users.sessions.createdAt')" width="165">
        <template #default="{ row }">
          {{ formatDateTime(row.created_at) }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {SessionOut} -->
      <ElTableColumn :label="t('users.sessions.lastSeenAt')" width="165">
        <template #default="{ row }">
          {{ formatDateTime(row.last_seen_at) }}
        </template>
      </ElTableColumn>
      <!-- @vue-generic {SessionOut} -->
      <ElTableColumn :label="t('users.sessions.ip')" min-width="110">
        <template #default="{ row }">{{ row.ip || EMPTY_VALUE }}</template>
      </ElTableColumn>
      <!-- @vue-generic {SessionOut} -->
      <ElTableColumn :label="t('users.sessions.device')" min-width="140">
        <template #default="{ row }">
          <span class="user-sessions__device" :title="row.user_agent ?? undefined">
            {{ deviceLabel(row.user_agent) }}
          </span>
          <StatusTag v-if="row.current" tone="primary" :label="t('users.sessions.current')" />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {SessionOut} -->
      <ElTableColumn :label="t('users.fields.actions')" width="72" align="right">
        <template #default="{ row }">
          <Can perm="iam.session.revoke">
            <ElButton
              v-if="canRevokeSession(row)"
              link
              type="danger"
              :loading="revoking === row.session_id"
              @click="revoke(row)"
            >
              {{ t('users.sessions.revoke') }}
            </ElButton>
          </Can>
        </template>
      </ElTableColumn>
      <template #empty>
        <EmptyState v-if="sessionsLoad.failed" :text="problemMessage(sessionsLoad.error)">
          <ElButton link type="primary" @click="load">{{ t('common.retry') }}</ElButton>
        </EmptyState>
        <EmptyState v-else :text="t('users.sessions.empty')" />
      </template>
    </ElTable>
  </div>
</template>

<style scoped lang="scss">
.user-sessions {
  &__toolbar {
    display: flex;
    justify-content: flex-end;
    margin-bottom: 12px;
  }

  &__device {
    margin-right: 6px;
  }
}
</style>
