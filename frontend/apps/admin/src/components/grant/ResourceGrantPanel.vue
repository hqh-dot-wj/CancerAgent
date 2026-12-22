<script setup lang="ts">
import { Can } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ElButton, ElTable, ElTableColumn, vLoading } from 'element-plus';
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import type { SubjectOut } from '@/api/directory';
import {
  type GrantLevel,
  type GrantOut,
  type GrantResourceType,
  removeGrant,
  setGrant,
  transferOwner,
} from '@/api/grants';
import ConfirmAction from '@/components/common/ConfirmAction.vue';
import { confirmed } from '@/components/common/confirm';
import EmptyState from '@/components/common/EmptyState.vue';
import { SubjectLabel, subjectKey, userBriefSubject } from '@/components/iam';
import { useSessionStore } from '@/stores/session';
import GrantAddForm from './GrantAddForm.vue';
import LevelSelect from './LevelSelect.vue';
import {
  addRisks,
  type GrantRisk,
  grantExclusions,
  joinSentences,
  levelChangeRisks,
  removeRisks,
} from './rules';
import TransferOwnerDialog from './TransferOwnerDialog.vue';
import { useResourceGrants } from './useResourceGrants';

/**
 * 资源详情页的「授权」页签：所有者（可转移）、添加授权、授权表（改级别、移除）。
 * 按钮按后端给的 my_actions、editable、removable 显示；选人还要 iam.directory.read。
 * 每次改动后重新拉列表；自己失去权限（403 / 404）时显示「无权查看授权」。
 * readonly 时（如资源删除中）只看：转移、添加、改级别、移除都不渲染。
 * @example <ResourceGrantPanel resource-type="knowledge_base" :resource-id="kb.id" />
 */
defineOptions({ name: 'ResourceGrantPanel' });

const props = withDefaults(
  defineProps<{
    resourceType: GrantResourceType;
    resourceId: string;
    readonly?: boolean;
  }>(),
  { readonly: false },
);

const { t } = useI18n();
const session = useSessionStore();
const panel = useResourceGrants(() => ({
  resourceType: props.resourceType,
  resourceId: props.resourceId,
}));
const transferVisible = ref(false);
/** 正在改级别的那一行，期间禁用它的下拉 */
const pendingKey = ref('');

const myUserId = computed(() => session.me?.user.id);
const grantableLevels = computed(() => panel.data?.grantable_levels ?? []);
const exclude = computed(() => (panel.data ? grantExclusions(panel.data) : []));
const showActions = computed(
  () => !props.readonly && (panel.data?.items.some((item) => item.removable) ?? false),
);

/** ElTableColumn 收集列定义时会拿空行 {} 调一次插槽，那时没有级别 */
function levelName(level: GrantLevel | undefined): string {
  return level === undefined ? EMPTY_VALUE : t(`grant.levels.${level}`);
}

function riskText(risks: readonly GrantRisk[], name: string): string {
  const level = (risk: GrantRisk) => (risk.level === undefined ? '' : levelName(risk.level));
  return joinSentences(
    risks.map((risk) => t(`grant.risks.${risk.key}`, { name, level: level(risk) })),
  );
}

async function addGrant(subject: SubjectOut, level: GrantLevel): Promise<boolean> {
  const risks = addRisks(subject, level);
  const message = riskText(risks, subject.name);
  if (
    risks.length > 0 &&
    !(await confirmed({ title: t('grant.add'), message, confirmText: t('grant.add') }))
  ) {
    return false;
  }
  const body = { subject_type: subject.subject_type, subject_id: subject.subject_id, level };
  return panel.mutate((resource) => setGrant(resource, body));
}

async function changeLevel(row: GrantOut, level: GrantLevel | undefined): Promise<void> {
  if (level === undefined || level === row.level) {
    return;
  }
  const risks = levelChangeRisks(row, level, myUserId.value);
  const message = riskText(risks, row.subject.name);
  if (
    risks.length > 0 &&
    !(await confirmed({ title: t('grant.changeLevel'), message, confirmText: t('grant.change') }))
  ) {
    return;
  }
  const { subject_type, subject_id } = row.subject;
  pendingKey.value = subjectKey(row.subject);
  try {
    await panel.mutate((resource) => setGrant(resource, { subject_type, subject_id, level }));
  } finally {
    pendingKey.value = '';
  }
}

function removeRow(row: GrantOut): Promise<boolean> {
  return panel.mutate((resource) => removeGrant(resource, row.subject));
}

function transfer(target: SubjectOut): Promise<boolean> {
  return panel.mutate((resource) => transferOwner(resource, target.subject_id));
}

function rowKey(row: GrantOut): string {
  return subjectKey(row.subject);
}
</script>

<template>
  <div v-loading="panel.loading" class="grant-panel">
    <EmptyState v-if="panel.status === 'denied'" :text="t('grant.denied')" />
    <EmptyState v-else-if="panel.status === 'failed'" :text="t('common.loadFailed')">
      <ElButton link type="primary" @click="panel.reload()">{{ t('common.retry') }}</ElButton>
    </EmptyState>
    <template v-else-if="panel.data">
      <div v-if="panel.data.owner" class="grant-panel__owner">
        <span class="grant-panel__owner-label">{{ t('grant.owner') }}</span>
        <SubjectLabel :subject="userBriefSubject(panel.data.owner)" />
        <Can
          v-if="!readonly"
          perm="iam.directory.read"
          :actions="panel.data.my_actions"
          action="transfer"
        >
          <ElButton link type="primary" @click="transferVisible = true">
            {{ t('grant.transfer') }}
          </ElButton>
        </Can>
      </div>

      <Can
        v-if="!readonly"
        perm="iam.directory.read"
        :actions="panel.data.my_actions"
        action="grant"
      >
        <GrantAddForm
          v-if="grantableLevels.length > 0"
          class="grant-panel__add"
          :levels="grantableLevels"
          :allow-everyone="panel.data.can_grant_everyone"
          :exclude="exclude"
          :submit="addGrant"
        />
      </Can>

      <ElTable :data="panel.data.items" :row-key="rowKey">
        <!-- @vue-generic {GrantOut} -->
        <ElTableColumn :label="t('grant.columns.subject')" min-width="220">
          <template #default="{ row }">
            <SubjectLabel :subject="row.subject" />
          </template>
        </ElTableColumn>
        <!-- @vue-generic {GrantOut} -->
        <ElTableColumn :label="t('grant.columns.level')" width="148">
          <template #default="{ row }">
            <LevelSelect
              v-if="row.editable && !readonly"
              :model-value="row.level"
              :levels="grantableLevels"
              size="small"
              :disabled="pendingKey === rowKey(row)"
              @update:model-value="(level) => changeLevel(row, level)"
            />
            <span v-else>{{ levelName(row.level) }}</span>
          </template>
        </ElTableColumn>
        <!-- @vue-generic {GrantOut} -->
        <ElTableColumn :label="t('grant.columns.grantedBy')" min-width="120">
          <template #default="{ row }">
            {{ row.granted_by?.display_name ?? EMPTY_VALUE }}
          </template>
        </ElTableColumn>
        <!-- @vue-generic {GrantOut} -->
        <ElTableColumn :label="t('grant.columns.grantedAt')" width="172">
          <template #default="{ row }">
            {{ formatDateTime(row.granted_at) }}
          </template>
        </ElTableColumn>
        <!-- @vue-generic {GrantOut} -->
        <ElTableColumn v-if="showActions" :label="t('grant.columns.actions')" width="96">
          <template #default="{ row }">
            <ConfirmAction
              v-if="row.removable"
              :label="t('grant.remove')"
              :message="riskText(removeRisks(row, myUserId), row.subject.name)"
              type="danger"
              link
              @confirm="removeRow(row)"
            />
          </template>
        </ElTableColumn>
        <template #empty>
          <EmptyState :text="t('grant.empty')" />
        </template>
      </ElTable>

      <TransferOwnerDialog
        v-if="panel.data.owner && !readonly"
        v-model="transferVisible"
        :owner="panel.data.owner"
        :submit="transfer"
      />
    </template>
  </div>
</template>

<style scoped lang="scss">
.grant-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 120px;

  &__owner {
    display: flex;
    gap: 12px;
    align-items: center;
    min-height: 32px;
  }

  &__owner-label {
    color: var(--ap-text-secondary);
  }
}
</style>
