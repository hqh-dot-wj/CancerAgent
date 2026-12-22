<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { EMPTY_VALUE, formatDateTime } from '@agent-platform/shared';
import { ArrowDown } from '@element-plus/icons-vue';
import {
  ElButton,
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElIcon,
  ElTable,
  ElTableColumn,
} from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { CredentialOut, ModelOut } from '@/api/modelHub';
import CredentialStatusTag from '../shared/CredentialStatusTag.vue';
import { credentialStatusAt } from '../shared/options';

defineOptions({ name: 'CredentialTable' });

/**
 * 供应商的凭据：只有前缀（后端也只返回前缀）。
 * 冷却已经结束的凭据按「正常」显示，「冷却至」不再显示过去的时间；失败计数为 0 时
 * 「连续失败」「最近错误」都显示「—」。
 * 有 model.manage 时出现行操作：编辑、测试（选这个供应商的一个模型）、换 Key、停用 / 启用、删除。
 * 「启用」同时负责恢复：无效、额度用尽、冷却中的也回到正常。
 */
const props = withDefaults(
  defineProps<{
    credentials: readonly CredentialOut[];
    /** 这个供应商的模型，「测试」从里面选；为空时不出现「测试」 */
    models?: readonly ModelOut[];
    /** 正在测试的凭据 */
    testing?: ReadonlySet<string>;
    /** 正在启用的凭据 */
    toggling?: ReadonlySet<string>;
  }>(),
  { models: () => [], testing: () => new Set<string>(), toggling: () => new Set<string>() },
);

const emit = defineEmits<{
  edit: [credential: CredentialOut];
  test: [credential: CredentialOut, modelId: string];
  rotate: [credential: CredentialOut];
  toggle: [credential: CredentialOut];
  remove: [credential: CredentialOut];
}>();

const { t } = useI18n();
const { has } = useCan();
const rows = computed(() => [...props.credentials]);
const canManage = computed(() => has('model.manage'));

function shownStatus(row: Partial<CredentialOut>): string | undefined {
  return row.status ? credentialStatusAt(row.status, row.cooldown_until) : undefined;
}

function cooldownText(row: Partial<CredentialOut>): string {
  if (!row.status || !row.cooldown_until) {
    return EMPTY_VALUE;
  }
  return shownStatus(row) === 'enabled' ? EMPTY_VALUE : formatDateTime(row.cooldown_until);
}

function failing(row: Partial<CredentialOut>): boolean {
  return (row.consecutive_failures ?? 0) > 0;
}

function toggleLabel(row: Partial<CredentialOut>): string {
  return t(shownStatus(row) === 'enabled' ? 'models.actions.disable' : 'models.actions.enable');
}

function onTest(row: CredentialOut, modelId: unknown): void {
  if (typeof modelId === 'string') {
    emit('test', row, modelId);
  }
}
</script>

<template>
  <ElTable
    class="credential-table"
    :data="rows"
    row-key="id"
    :empty-text="t('models.providers.credentials.empty')"
  >
    <ElTableColumn
      prop="label"
      :label="t('models.providers.credentials.columns.label')"
      min-width="120"
    />
    <!-- @vue-generic {CredentialOut} -->
    <ElTableColumn :label="t('models.providers.credentials.columns.prefix')" min-width="130">
      <template #default="{ row }">
        <code class="credential-table__prefix">{{ row.secret_prefix }}</code>
      </template>
    </ElTableColumn>
    <ElTableColumn
      prop="priority"
      :label="t('models.providers.credentials.columns.priority')"
      width="80"
    />
    <ElTableColumn
      prop="weight"
      :label="t('models.providers.credentials.columns.weight')"
      width="70"
    />
    <!-- @vue-generic {CredentialOut} -->
    <ElTableColumn :label="t('models.providers.credentials.columns.status')" width="100">
      <template #default="{ row }">
        <CredentialStatusTag :status="row.status" :cooldown-until="row.cooldown_until" />
      </template>
    </ElTableColumn>
    <!-- @vue-generic {CredentialOut} -->
    <ElTableColumn :label="t('models.providers.credentials.columns.cooldownUntil')" width="160">
      <template #default="{ row }">{{ cooldownText(row) }}</template>
    </ElTableColumn>
    <!-- @vue-generic {CredentialOut} -->
    <ElTableColumn :label="t('models.providers.credentials.columns.failures')" width="90">
      <template #default="{ row }">
        {{ failing(row) ? row.consecutive_failures : EMPTY_VALUE }}
      </template>
    </ElTableColumn>
    <!-- @vue-generic {CredentialOut} -->
    <ElTableColumn
      :label="t('models.providers.credentials.columns.lastError')"
      min-width="160"
      show-overflow-tooltip
    >
      <template #default="{ row }">
        <span class="credential-table__error">
          {{ failing(row) && row.last_error ? row.last_error : EMPTY_VALUE }}
        </span>
      </template>
    </ElTableColumn>
    <!-- @vue-generic {CredentialOut} -->
    <ElTableColumn
      v-if="canManage"
      :label="t('models.providers.credentials.columns.actions')"
      width="250"
      fixed="right"
    >
      <template #default="{ row }">
        <div class="credential-table__actions">
          <ElButton link type="primary" @click="emit('edit', row)">
            {{ t('models.actions.edit') }}
          </ElButton>
          <ElDropdown
            v-if="models.length > 0"
            trigger="click"
            @command="(modelId: unknown) => onTest(row, modelId)"
          >
            <ElButton
              link
              type="primary"
              class="credential-table__test"
              :loading="testing.has(row.id)"
            >
              {{ t('models.actions.test') }}
              <ElIcon class="el-icon--right"><ArrowDown /></ElIcon>
            </ElButton>
            <template #dropdown>
              <ElDropdownMenu>
                <ElDropdownItem v-for="model in models" :key="model.id" :command="model.id">
                  {{ model.display_name }}
                </ElDropdownItem>
              </ElDropdownMenu>
            </template>
          </ElDropdown>
          <ElButton link type="primary" @click="emit('rotate', row)">
            {{ t('models.actions.rotate') }}
          </ElButton>
          <ElButton
            link
            type="primary"
            :loading="toggling.has(row.id)"
            @click="emit('toggle', row)"
          >
            {{ toggleLabel(row) }}
          </ElButton>
          <ElButton link type="danger" @click="emit('remove', row)">
            {{ t('models.actions.delete') }}
          </ElButton>
        </div>
      </template>
    </ElTableColumn>
  </ElTable>
</template>

<style scoped lang="scss">
.credential-table {
  &__prefix {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 12px;
  }

  &__error {
    color: var(--ap-text-secondary);
  }

  &__actions {
    display: inline-flex;
    gap: 12px;
    align-items: center;

    :deep(.el-button + .el-button) {
      margin-left: 0;
    }
  }
}
</style>
