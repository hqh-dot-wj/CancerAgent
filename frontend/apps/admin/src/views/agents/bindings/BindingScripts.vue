<script setup lang="ts">
import { useI18n } from 'vue-i18n';
import StatusTag from '@/components/common/StatusTag.vue';
import type { ScriptRow } from './bindingForm';

/**
 * 技能的脚本，只读（store-v1.md 12.2）：技能整体绑定，不逐个选。名字、说明，有外部副作用的标「有副作用」
 * 「需确认」（一律要确认），没有副作用的在打开「需要确认」时也标「需确认」。
 */
defineOptions({ name: 'BindingScripts' });

defineProps<{
  rows: readonly ScriptRow[];
  requireConfirmation: boolean;
}>();

const { t } = useI18n();
</script>

<template>
  <p v-if="rows.length === 0" class="binding-scripts__empty">
    {{ t('agentTools.dialog.noScripts') }}
  </p>
  <ul v-else class="binding-scripts">
    <li v-for="row in rows" :key="row.name" class="binding-scripts__row">
      <span class="binding-scripts__text">
        <code class="binding-scripts__name">{{ row.name }}</code>
        <span v-if="row.description" class="binding-scripts__description">
          {{ row.description }}
        </span>
      </span>
      <span class="binding-scripts__tags">
        <StatusTag
          v-if="row.sideEffect"
          tone="warning"
          :label="t('agentTools.dialog.sideEffect')"
        />
        <StatusTag
          v-if="row.sideEffect || requireConfirmation"
          tone="primary"
          :label="t('agentTools.dialog.needsConfirm')"
        />
      </span>
    </li>
  </ul>
</template>

<style scoped lang="scss">
.binding-scripts {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  max-height: 280px;
  padding: 0;
  margin: 0;
  overflow-y: auto;
  list-style: none;

  &__row {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    justify-content: space-between;
    line-height: 20px;
  }

  &__text {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }

  &__name {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 13px;
    color: var(--ap-text-primary);
    overflow-wrap: anywhere;
  }

  &__description {
    font-size: 12px;
    color: var(--ap-text-secondary);
  }

  &__tags {
    display: flex;
    flex-shrink: 0;
    gap: 4px;
  }

  &__empty {
    margin: 0;
    font-size: 14px;
    color: var(--ap-text-secondary);
  }
}
</style>
