<script setup lang="ts">
import { useCan } from '@agent-platform/auth';
import { formatDateTime } from '@agent-platform/shared';
import { ElButton } from 'element-plus';
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';
import type { ToolOut } from '@/api/tools';
import PageHeader from '@/components/common/PageHeader.vue';
import StatusTag from '@/components/common/StatusTag.vue';
import { useToolActions } from '../list/useToolActions';
import ToolStateTag from '../ToolStateTag.vue';

/**
 * 详情页头（toolhub-v1.md 12.4、executor-v1.md 11.3）：标题是工具名，右侧「同步」「停用」或「启用」
 * （要 tool.manage，已吊销的不出现；函数工具没有「同步」）。下一行读数：
 * - MCP 工具：状态、操作数、待复核数（大于 0 时）、最近同步；
 * - 函数工具：状态、当前版本，还没发布过时是「未发布」。
 * 操作成功后 emit changed。
 */
defineOptions({ name: 'ToolHeader' });

const props = defineProps<{
  tool: ToolOut;
}>();

const emit = defineEmits<{
  changed: [];
}>();

const { t } = useI18n();
const { has } = useCan();
const actions = useToolActions(() => emit('changed'));
const operable = computed(() => has('tool.manage') && props.tool.status !== 'revoked');
const busy = computed(() => actions.busy.has(props.tool.id));
const isFunction = computed(() => props.tool.type === 'function');
const versionNumber = computed(() => props.tool.function?.current_version_number ?? null);
</script>

<template>
  <PageHeader :title="tool.name">
    <template v-if="operable" #actions>
      <ElButton v-if="!isFunction" :disabled="busy" @click="actions.sync(tool)">
        {{ t('tools.actions.sync') }}
      </ElButton>
      <ElButton :disabled="busy" @click="actions.toggle(tool)">
        {{ t(tool.status === 'disabled' ? 'tools.actions.enable' : 'tools.actions.disable') }}
      </ElButton>
    </template>
  </PageHeader>
  <div class="tool-header">
    <ToolStateTag :status="tool.status" :sync-status="tool.sync_status" />
    <template v-if="isFunction">
      <span v-if="versionNumber !== null" class="tool-header__reading">
        <span class="tool-header__label">{{ t('tools.detail.readings.version') }}</span>
        <span class="tool-header__value">
          {{ t('tools.function.version', { version: versionNumber }) }}
        </span>
      </span>
      <StatusTag v-else tone="warning" :label="t('tools.detail.unpublished')" />
    </template>
    <template v-else>
      <span class="tool-header__reading">
        <span class="tool-header__label">{{ t('tools.detail.readings.operations') }}</span>
        <span class="tool-header__value">{{ tool.operation_count }}</span>
      </span>
      <StatusTag
        v-if="tool.pending_review_count > 0"
        tone="warning"
        :label="`${t('tools.detail.readings.pending')} ${tool.pending_review_count}`"
      />
      <span class="tool-header__reading">
        <span class="tool-header__label">{{ t('tools.detail.readings.lastSynced') }}</span>
        <span class="tool-header__value">{{ formatDateTime(tool.last_synced_at) }}</span>
      </span>
    </template>
  </div>
</template>

<style scoped lang="scss">
.tool-header {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 24px;
  align-items: center;
  margin: -8px 0 16px;

  &__reading {
    display: flex;
    gap: 6px;
    align-items: baseline;
  }

  &__label {
    font-size: 13px;
    color: var(--ap-text-secondary);
  }

  &__value {
    font-size: 14px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    color: var(--ap-text-primary);
  }
}
</style>
