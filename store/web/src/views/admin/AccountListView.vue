<script setup lang="ts">
import { ElInput, ElOption, ElSelect, ElTableColumn } from 'element-plus';
import { ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { disableAccount, enableAccount, listAccounts } from '@/api/accounts';
import type { Account, AccountKind, ActiveStatus } from '@/api/types';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import CursorTable from '@/components/common/CursorTable.vue';
import FilterBar from '@/components/common/FilterBar.vue';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useCursorList } from '@/composables/useCursorList';
import { useDebounced } from '@/composables/useDebounced';
import { useSessionStore } from '@/stores/session';
import { EMPTY_VALUE, formatTime } from '@/utils/format';
import { SEARCH_MAX_LENGTH } from '@/utils/limits';

/** 账号列表，仓库管理员用。仓库人员由命令行创建，发布者的账号靠邀请（store-v1.md 4.2） */
defineOptions({ name: 'AccountListView' });

const KINDS: readonly AccountKind[] = ['staff', 'publisher'];
const STATUSES: readonly ActiveStatus[] = ['active', 'disabled'];

const { t } = useI18n();
const session = useSessionStore();
const keyword = ref('');
const q = ref('');
const kind = ref<AccountKind>();
const status = ref<ActiveStatus>();
const search = useDebounced((value: string) => (q.value = value.trim()));
const list = useCursorList<Account>((cursor) =>
  listAccounts({ q: q.value, kind: kind.value, status: status.value, cursor }),
);

watch([q, kind, status], () => void list.reset());

/** 仓库人员写角色，发布者写所属的发布者和角色 */
function belonging(account: Account): string {
  if (account.staff_role) {
    return t(`accounts.staffRole.${account.staff_role}`);
  }
  const { publisher } = account;
  return publisher
    ? `${publisher.display_name} ${t(`members.role.${publisher.role}`)}`
    : EMPTY_VALUE;
}
</script>

<template>
  <div>
    <PageHeader :title="t('menus.accounts')" />
    <FilterBar>
      <ElInput
        v-model="keyword"
        name="q"
        :placeholder="t('accounts.search')"
        :aria-label="t('accounts.search')"
        :maxlength="SEARCH_MAX_LENGTH"
        clearable
        @input="search.schedule"
        @change="search.flush"
        @clear="search.flush('')"
      />
      <ElSelect
        v-model="kind"
        :placeholder="t('accounts.columns.kind')"
        :aria-label="t('accounts.columns.kind')"
        clearable
      >
        <ElOption
          v-for="value in KINDS"
          :key="value"
          :value="value"
          :label="t(`accounts.kind.${value}`)"
        />
      </ElSelect>
      <ElSelect
        v-model="status"
        :placeholder="t('accounts.columns.status')"
        :aria-label="t('accounts.columns.status')"
        clearable
      >
        <ElOption
          v-for="value in STATUSES"
          :key="value"
          :value="value"
          :label="t(`accounts.status.${value}`)"
        />
      </ElSelect>
    </FilterBar>
    <CursorTable :list="list" :empty-text="t('accounts.empty')" row-key="id">
      <!-- @vue-generic {Account} -->
      <ElTableColumn
        prop="display_name"
        :label="t('members.columns.name')"
        min-width="130"
        show-overflow-tooltip
      />
      <!-- @vue-generic {Account} -->
      <ElTableColumn prop="email" :label="t('auth.email')" min-width="200" show-overflow-tooltip />
      <!-- @vue-generic {Account} -->
      <ElTableColumn :label="t('accounts.columns.kind')" width="100">
        <template #default="{ row }">
          <template v-if="row.kind">{{ t(`accounts.kind.${row.kind}`) }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Account} -->
      <ElTableColumn :label="t('accounts.columns.belonging')" min-width="150" show-overflow-tooltip>
        <template #default="{ row }">
          <template v-if="row.id">{{ belonging(row) }}</template>
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Account} -->
      <ElTableColumn :label="t('totp.title')" width="100">
        <template #default="{ row }">
          <StatusTag
            v-if="row.id"
            :tone="row.totp_enabled ? 'success' : 'info'"
            :label="t(row.totp_enabled ? 'totp.bound' : 'totp.unbound')"
          />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Account} -->
      <ElTableColumn :label="t('accounts.columns.status')" width="90">
        <template #default="{ row }">
          <StatusTag
            v-if="row.status"
            :tone="row.status === 'active' ? 'success' : 'info'"
            :label="t(`accounts.status.${row.status}`)"
          />
        </template>
      </ElTableColumn>
      <!-- @vue-generic {Account} -->
      <ElTableColumn :label="t('common.createdAt')" width="150">
        <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
      </ElTableColumn>
      <!-- @vue-generic {Account} -->
      <ElTableColumn :label="t('common.actions')" width="90">
        <template #default="{ row }">
          <ConfirmAction
            v-if="row.status === 'active' && row.id !== session.me?.id"
            :label="t('accounts.disable')"
            :title="t('accounts.disableTitle', { name: row.display_name })"
            :message="t('accounts.disableWarning')"
            type="danger"
            link
            @confirm="disableAccount(row.id).finally(list.reload)"
          />
          <ConfirmAction
            v-else-if="row.status === 'disabled'"
            :label="t('accounts.enable')"
            :title="t('accounts.enableTitle', { name: row.display_name })"
            :message="t('accounts.enableWarning')"
            type="primary"
            link
            @confirm="enableAccount(row.id).finally(list.reload)"
          />
        </template>
      </ElTableColumn>
    </CursorTable>
  </div>
</template>
